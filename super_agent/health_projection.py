"""Project a raw health snapshot onto the small, JSON-safe view a UI can trust.

The snapshot :mod:`super_agent.health` stores, and the runner's ``health()``
aggregate, carry everything the host knows: component internals, config-derived
rows, and whatever a deployment happened to attach. A status surface must not
publish that whole dict - its shape changes with every field added anywhere,
and the next field added could be a credential. This module answers four
questions from the raw dict and nothing else:

* **is the engine alive** - a real pid, a phase that is not ``stopped``, a fresh
  timestamp, and ``running`` true. All four must agree. Each one failing is a
  different way to be dead (a killed process, a clean stop, a stuck loop), and a
  watchdog cannot act on "probably".
* **is it ready** - alive, and no component reporting a fault.
* **is it degraded** - a component fault, the engine's own ``degraded`` report,
  or no usable timestamp at all.
* **what is the one error to show** - the first critical one, else the engine's
  own, else the first optional one.

The three facts the verdict was built from are published beside it -
``process_alive``, ``heartbeat_fresh`` and ``last_loop_age_s`` - so a page can
word "dead" / "stalled" / "stopped" without probing the pid or ageing the
heartbeat a second time. Those two probes are how a page and ``/healthz`` end up
disagreeing about one deployment.

Timestamps arrive in two shapes in this repository: epoch seconds (heartbeat
files, ``heartbeat_ts``) and ISO-8601 UTC (``last_loop_at``, ``last_round_at``).
Both are accepted, and the first valid one among :data:`TIME_FIELDS` wins - in
that order, because the loop timestamp is the strongest evidence that work is
moving. A naive ISO string is read as UTC, the same way
:func:`super_agent.timefmt.instant` reads one.

The output is a fixed-key dict (:data:`OUTPUT_FIELDS`), built key by key rather
than copied and pruned: a blacklist is a promise about the fields that exist
today, and the next field added anywhere would be published until someone
remembered to block it.

Component rows are projected through the same whitelist as the existing read API;
a newly attached field is never published merely because it appeared in the input.
The fault rules mirror
:func:`super_agent.launcher_parts.readapi.health_payload` so the two status
surfaces cannot disagree:

* an **optional** row that is off on purpose is not a fault. ``last_error`` of
  ``""`` or the ``"disabled"`` sentinel means "switched off", not "failed".
* a **critical** row that is off is a fault: only ``optional`` severity carries
  the right to be absent.
* a stalled row, a row with ``last_error``, or a service that started and
  returned are faults at either severity.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone

#: Where the "last progress" instant may come from, strongest evidence first.
TIME_FIELDS = ("last_loop_at", "last_round_at", "heartbeat_at", "heartbeat_ts")
DEFAULT_STALE_AFTER_S = 300.0

#: The whole published surface. A caller may serialise the result directly.
OUTPUT_FIELDS = ("engine_alive", "running", "ready", "degraded", "last_error",
                 "components", "phase", "pid", "last_seen_at",
                 "process_alive", "heartbeat_fresh", "last_loop_age_s")

#: ``last_error`` values that mean "switched off", not "failed".
_OFF_SENTINELS = ("", "disabled")

#: The existing read API's component whitelist; unknown fields stay private.
COMPONENT_FIELDS = ("enabled", "running", "kind", "started", "last_started_at",
                    "last_success_at", "last_error", "overrun", "stalled", "runs",
                    "severity")
OPTIONAL_COMPONENT_FIELDS = ("supervisor", "heartbeat_problem", "session_problem",
                             "config_problem")


def project(snapshot: dict, *, now: float,
            stale_after_s: float = DEFAULT_STALE_AFTER_S,
            process_state=None) -> dict:
    """Raw snapshot -> the fixed view. Never mutates ``snapshot``.

    ``now`` and ``stale_after_s`` are passed in rather than read from the clock
    so a caller (and a test) can pin time; a projection that reads the clock
    itself cannot be tested for the boundary it exists to enforce.
    """
    snap = snapshot if isinstance(snapshot, dict) else {}
    seen = _seen_at(snap)
    fresh = seen is not None and (float(now) - seen) <= float(stale_after_s)
    age = None if seen is None else max(0.0, float(now) - seen)
    pid = _pid(snap.get("pid"))
    phase = _text(snap.get("phase")) or None
    stopped = bool(phase and phase.strip().lower() == "stopped")
    if process_state is None:
        from .pidlock import process_state as probe
    else:
        probe = process_state
    # ``None`` from the probe is "no probe could tell", not "gone": it cannot
    # make an engine alive, and it must not be published as a corpse either.
    process_alive = None if pid is None else probe(pid)
    alive = bool(pid is not None and phase is not None and not stopped and fresh
                 and snap.get("running") is True and process_alive is True)
    components = _safe_components(snap.get("components"))
    reported = _text(snap.get("last_error")).strip()
    self_degraded = bool(snap.get("degraded"))
    clean_stop = stopped and not (reported or self_degraded or snap.get("stalled"))
    critical, optional = ([], []) if clean_stop else _faults(components)
    # The engine's own report is a fault this judge must read: the runner sets
    # ``degraded`` with a reason, and a surface that re-checks the flag beside
    # this one is a second rule that can disagree with it.
    stalled = bool(snap.get("running") is True and not stopped and not fresh)
    if self_degraded and not reported:
        reported = "engine self-reported degraded without a reason"
    if stalled and not reported:
        reported = "engine made no round progress within the freshness budget"
    last_error = (critical or ([reported] if reported else []) or optional or [""])[0]
    failed = bool(critical or optional or reported or self_degraded or stalled)
    return {
        "engine_alive": alive,
        "running": alive,
        "ready": bool(alive and not failed),
        "degraded": bool(failed or (seen is None and not clean_stop)),
        "last_error": last_error,
        "components": components,
        "phase": phase,
        "pid": pid,
        "last_seen_at": _iso(seen),
        "process_alive": process_alive,
        "heartbeat_fresh": bool(fresh),
        "last_loop_age_s": age,
    }


def _seen_at(snap: dict) -> float | None:
    """First usable timestamp in :data:`TIME_FIELDS`, as epoch seconds."""
    for name in TIME_FIELDS:
        moment = _instant(snap.get(name))
        if moment is not None:
            return moment
    return None


def _instant(value) -> float | None:
    """Epoch seconds or ISO-8601 -> epoch seconds; ``None`` when unusable.

    ``bool`` is refused before ``int``: ``True`` is an ``int`` in Python and
    would otherwise read as the epoch instant ``1970-01-01T00:00:01Z``.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return _finite(float(value))
    text = str(value).strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            return _finite(float(text))
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return _finite(stamp.timestamp())


def _finite(value: float) -> float | None:
    return value if math.isfinite(value) else None


def _iso(instant: float | None) -> str | None:
    """Epoch seconds -> ``YYYY-MM-DDTHH:MM:SSZ``, or ``None``.

    An instant ``time`` cannot format (a number far outside the calendar) is
    reported as unknown rather than raised: one bad row must not take the whole
    projection with it.
    """
    if instant is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(instant))
    except (OSError, OverflowError, ValueError):
        return None


def _pid(value) -> int | None:
    """A pid is a positive ``int``; a bool, a float and a string are not one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _text(value) -> str:
    return "" if value is None else str(value)


def _severity(row: dict) -> str:
    """``optional`` only when the row says so; everything else is critical."""
    return "optional" if _text(row.get("severity")).strip() == "optional" else "critical"


def component_reason(row: dict) -> str:
    """The one sentence this row contributes to health, or ``""`` when clean."""
    severity = _severity(row)
    error = _text(row.get("last_error")).strip()
    if not bool(row.get("enabled", True)):
        if severity == "optional" and error in _OFF_SENTINELS:
            return ""
        return error or "disabled"
    if bool(row.get("stalled")):
        return "stalled"
    if error:
        return error
    if (_text(row.get("kind")) == "service" and bool(row.get("started"))
            and not bool(row.get("running"))):
        return "service returned"
    return ""


def _safe_components(value) -> dict:
    """Project only known component fields; unknown values are never published."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, row in value.items():
        if not isinstance(row, dict):
            continue
        kept = {field: row.get(field) for field in COMPONENT_FIELDS}
        kept.update({field: row[field] for field in OPTIONAL_COMPONENT_FIELDS
                     if row.get(field)})
        out[str(name)] = kept
    return out


def _faults(components: dict) -> tuple[list[str], list[str]]:
    """(critical reasons, optional reasons), each in the components' own order.

    A row that is not a dict is skipped, not judged: it carries no field this
    projection can read, and inventing a fault from a shape error would report
    a failure the host never had.
    """
    critical: list[str] = []
    optional: list[str] = []
    for row in components.values():
        if not isinstance(row, dict):
            continue
        reason = component_reason(row)
        if not reason:
            continue
        (optional if _severity(row) == "optional" else critical).append(reason)
    return critical, optional


__all__ = ["OUTPUT_FIELDS", "TIME_FIELDS", "project"]
