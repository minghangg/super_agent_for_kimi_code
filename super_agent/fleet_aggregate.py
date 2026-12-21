"""Read-only aggregation across the fleet's project runtime roots (P5 S4).

What it answers
---------------
``fleet status`` needs one row per project: who it is (key, repo, flow), is it
running (lease state, health snapshot), what is it doing (latest round,
pending work), what is wrong (failures), how much needs a human
(``needs_person``/outbox waiting). All of that is already written by the
project process; this module only **reads** it and projects a fixed row.

Three rules the shape encodes
-----------------------------
* **unreadable is not idle.** A project whose ``health.json`` cannot be parsed,
  whose directory is absent, or whose lease cannot be judged is reported
  ``unknown`` (or ``disabled`` when the spec says so) with the reason - never
  "0 pending". "No work" and "cannot see the work" are different facts, and
  reporting the second as the first is the silence this repository refuses.
* **by project key, never by issue number.** Every row and every counter carries
  its project key, and `needs_person`/outbox entries are read from that
  project's own runtime root. Two projects with issue 7 are two rows; nothing is
  ever keyed on the bare number.
* **no shared cache, no copy.** The aggregate reads each project root directly
  every time. There is no cross-project cache and no global index: a cached row
  could outlive the lease it describes. The only thing carried per row is the
  ``generation`` (the lease's generation, else a stat/seq fingerprint), which is
  the caller's hint that the row is fresh - not a cached copy of the data.

One project's fault cannot take the aggregate down: every read is wrapped so a
single failure becomes that row's ``unknown`` and the other rows stand.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import assignments as asg_mod
from . import fleet_lease, health_projection, index_guard, needs
from .project_spec import ProjectSpec
from .store_outbox import OUTBOX_RECONCILE, OUTBOX_UNCERTAIN, OUTBOX_WAITING, UNFINISHED

#: Health files read from a project runtime root. Names match ``Store``.
HEALTH_NAME = "health.json"
INDEX_NAME = "index.json"
OUTBOX_STATE_NAME = "outbox_state.json"

#: Status per row. ``unknown`` is "the read failed"; ``disabled`` is "declared
#: off"; neither may ever be spelled as "idle" or "0 pending".
STATES = ("healthy", "degraded", "stale", "stopped", "unknown", "disabled")

#: How old a health snapshot may be before the row is called ``stale`` even if
#: it says ``running``. The engine's own projection uses the same default.
STALE_AFTER_S = health_projection.DEFAULT_STALE_AFTER_S


def _safe(read, default, *args, **kwargs):
    """Run one read; any failure becomes ``(default, reason)`` for this row only."""
    try:
        return read(*args, **kwargs), ""
    except Exception as exc:            # noqa: BLE001  one row must not kill the rest
        return default, f"{type(exc).__name__}: {exc}"


def _fingerprint(root: Path, lease: dict) -> str:
    """Whatever identifies "this snapshot": lease generation, else a stat stamp.

    ``""`` when nothing identifiable can be read, which the caller reads as "do
    not cache this row".
    """
    generation = str((lease or {}).get("generation") or "").strip()
    if generation:
        return generation
    try:
        stat = (root / HEALTH_NAME).stat()
        return f"h-{stat.st_mtime_ns}-{stat.st_size}"
    except OSError:
        return ""


def _counts(index: dict) -> dict:
    """Active assignments, blocked ones, and open person items - by this index only."""
    rows = (index or {}).get("assignments") or {}
    blocked = 0
    for rec in rows.values():
        if isinstance(rec, dict) and str(rec.get("status") or "") == "blocked":
            blocked += 1
    person = 0
    for key, rec in ((index or {}).get("issues") or {}).items():
        if not isinstance(rec, dict):
            continue
        for entry in rec.get("needs_person") or []:
            if isinstance(entry, dict) and needs.is_open(index, key, entry):
                person += 1
    return {"active_assignments": len(asg_mod.active_assignments(index or {})),
            "blocked_assignments": blocked, "needs_person": person}


def _outbox(state: dict) -> dict:
    """Unfinished outbox rows, and the two that are waiting on a person."""
    rows = (state or {}).get("actions") or {}
    waiting = uncertain = 0
    for rec in rows.values():
        if not isinstance(rec, dict):
            continue
        status = str(rec.get("status") or "")
        if status == OUTBOX_WAITING:
            waiting += 1
        elif status in (OUTBOX_UNCERTAIN, OUTBOX_RECONCILE):
            uncertain += 1
    unfinished = sum(1 for rec in rows.values()
                     if isinstance(rec, dict)
                     and str(rec.get("status") or "") in UNFINISHED)
    return {"unfinished": unfinished, "waiting_person": waiting,
            "uncertain": uncertain}


def _health_row(root: Path, snapshot: dict | None, now: float) -> tuple[dict, str]:
    """``(fields, state)`` from the snapshot alone; ``("", unknown)`` when absent.

    The state here is the **work** state: what the snapshot says the engine is
    doing. Liveness of the pid is the lease's question (it carries the identity
    probes), so this function never probes a process - a snapshot that says
    ``running`` with a stale timestamp is ``stale``, and one with no ``running``
    flag at all is ``unknown`` rather than ``stopped``.
    """
    if snapshot is None:
        return {"phase": None, "running": None, "last_loop_at": None}, "unknown"
    # ``process_state`` answers "no probe": liveness belongs to the lease, and a
    # second probe here is how two status surfaces come to disagree.
    view = health_projection.project(snapshot, now=now, stale_after_s=STALE_AFTER_S,
                                     process_state=lambda _pid: None)
    fields = {"phase": view["phase"], "running": view["running"],
              "last_loop_at": view["last_seen_at"],
              "last_loop_age_s": view["last_loop_age_s"],
              "last_error": view["last_error"]}
    if view["phase"] == "stopped":
        return fields, "stopped"
    if view["running"] is None:
        return fields, "unknown"
    if not view["heartbeat_fresh"]:
        return fields, "stale"
    if view["degraded"] or view["last_error"]:
        return fields, "degraded"
    return fields, "healthy"


def project_row(spec: ProjectSpec, runtime_root, *, now: float,
                locked: bool = False) -> dict:
    """One project's row. Never raises: every fault becomes this row's field."""
    root = Path(runtime_root)
    row: dict = {
        "key": spec.key, "repo": spec.repo, "cwd": str(spec.cwd),
        "flow": "at" if spec.at_mode else "standard",
        "source_provider": spec.source_provider,
        "runtime_root": str(root),
        "state": "unknown", "reason": "", "generation": "",
        "lease_state": "", "pid": None, "phase": None, "running": None,
        "last_loop_at": None, "last_loop_age_s": None, "last_error": "",
        "active_assignments": None, "blocked_assignments": None,
        "needs_person": None, "needs_sr": None,
        "outbox_unfinished": None, "outbox_waiting_person": None,
        "outbox_uncertain": None, "read_problems": [],
    }
    if locked:
        row.update(state="disabled", reason="项目已禁用")
        return row
    if not root.is_dir():
        row.update(state="unknown", reason=f"runtime 目录不存在：{root}")
        return row

    lease, lease_problem = _safe(fleet_lease.assess, {}, root,
                                 project_key=spec.key, now=now)
    if lease_problem:
        row["read_problems"].append(f"lease: {lease_problem}")
    row["lease_state"] = str((lease or {}).get("state") or "unknown")
    row["pid"] = (lease or {}).get("pid")
    row["generation"] = _fingerprint(root, (lease or {}).get("lease") or {})

    snapshot, health_problem = _safe(_decode_health, None, root)
    if health_problem:
        row["read_problems"].append(f"health: {health_problem}")
    fields, health_state = _health_row(root, snapshot, now)
    row.update(fields)

    index, index_problem = _safe(_read_index, None, root)
    if index_problem:
        row["read_problems"].append(f"index: {index_problem}")
    if index is not None:
        row.update(_counts(index))
    state_doc, outbox_problem = _safe(_read_outbox, None, root)
    if outbox_problem:
        row["read_problems"].append(f"outbox: {outbox_problem}")
    if state_doc is not None:
        counts = _outbox(state_doc)
        row.update(outbox_unfinished=counts["unfinished"],
                   outbox_waiting_person=counts["waiting_person"],
                   outbox_uncertain=counts["uncertain"])

    # "needs SR" = everything a person must decide: open person items plus
    # outbox rows waiting on one. Counted from this project's own files only.
    if row["needs_person"] is not None or row["outbox_waiting_person"] is not None:
        row["needs_sr"] = int(row["needs_person"] or 0) + int(
            row["outbox_waiting_person"] or 0)

    state, reason = _verdict(row, health_state, lease)
    row.update(state=state, reason=reason)
    return row


def _decode_health(root: Path):
    """The raw snapshot, or a named refusal for a corrupt one.

    ``health.read`` folds a parse failure into ``{}``, which is the same answer
    as "the file is absent". Here that difference decides ``unknown`` versus
    "no snapshot yet", so the file is parsed directly and a bad one raises.
    """
    path = root / HEALTH_NAME
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"{HEALTH_NAME} 顶层是 {type(data).__name__}")
    return data


def _read_index(root: Path):
    """The index, or ``None`` when there is none yet.

    A missing ``index.json`` means no round has completed in this root, so the
    counts are "not known yet", not zero. Reporting ``0`` there is the silent
    "no work" this module refuses; the row's other fields still say what is
    known.
    """
    data, kind, error = index_guard.read(root / INDEX_NAME)
    if kind == index_guard.MISSING:
        return None
    if kind:
        raise OSError(f"{kind}: {error}")
    if not isinstance(data, dict):
        raise TypeError(f"{INDEX_NAME} 顶层是 {type(data).__name__}")
    return data


def _read_outbox(root: Path):
    from . import outbox_guard

    data, kind, error = outbox_guard.read(root / OUTBOX_STATE_NAME)
    if kind == outbox_guard.MISSING:
        return None                        # no dispatch happened: "unknown", not 0
    if kind:
        raise OSError(f"{kind}: {error}")
    return data


def _verdict(row: dict, health_state: str, lease) -> tuple[str, str]:
    """The one state a row reports, and why. ``unknown`` always beats a guess."""
    lease_state = str((lease or {}).get("state") or "")
    if lease_state in ("unmanaged", "mismatch", "unknown"):
        why = str((lease or {}).get("reason") or "")
        return "unknown", f"{lease_state}：{why}" if why else lease_state
    if row["phase"] is None:
        reason = (row["read_problems"][0] if row["read_problems"]
                  else "没有 health.json，也没有 lease")
        return "unknown", reason
    if health_state == "degraded":
        return "degraded", str(row.get("last_error") or "") or "组件报告故障"
    if health_state == "stopped":
        return "stopped", "进程已停止"
    if health_state == "stale":
        return "stale", str(row.get("last_error") or "") or "心跳已过期"
    return health_state, ""


def aggregate(specs: dict, *, control_root, runtimes: dict | None = None,
              locked: set | None = None, now: float) -> dict:
    """One row per project, keyed by project key. Pure read, never raises.

    ``runtimes`` overrides the default ``<control_root>/projects/<key>/runtime``
    layout (tests); ``locked`` names projects the caller has disabled.
    """
    from .fleet_controller import PROJECTS_DIR

    control = Path(control_root)
    locked = set(locked or ())
    rows: dict = {}
    for key, spec in specs.items():
        root = (runtimes or {}).get(key) or control / PROJECTS_DIR / key / "runtime"
        rows[key] = project_row(spec, root, now=now, locked=key in locked)
    counts: dict[str, int] = {}
    for row in rows.values():
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {"projects": rows, "counts": counts,
            "needs_sr_total": sum(int(row["needs_sr"] or 0) for row in rows.values()
                                  if isinstance(row.get("needs_sr"), int)),
            "ready": bool(rows) and all(row["state"] == "healthy"
                                        for row in rows.values())}


def render_table(report: dict) -> str:
    """The human-readable form: one line per project, then a totals line.

    A ``-`` means "not read"; it is never printed as ``0``, so a missing file
    cannot look like an empty queue.
    """
    header = ("KEY", "STATE", "REPO", "FLOW", "LOOP", "PEND", "SR", "LEASE", "WHY")
    lines = ["  ".join(header)]
    for key, row in report["projects"].items():
        cells = (key, row["state"], row["repo"], row["flow"],
                 _show(row["last_loop_at"]), _show(row["active_assignments"]),
                 _show(row["needs_sr"]), row.get("lease_state") or "-",
                 (row["reason"] or "")[:44])
        lines.append("  ".join(str(cell) for cell in cells))
    totals = ", ".join(f"{state}={count}"
                       for state, count in sorted(report["counts"].items()))
    lines.append(f"总计：{totals or '无项目'}；需要 SR：{report['needs_sr_total']}")
    return "\n".join(lines)


def _show(value) -> str:
    if value is None or value == "":
        return "-"
    return str(value)


def runtime_paths(control_root, keys) -> dict:
    """``{key: runtime_root}`` for the default layout (caller convenience)."""
    from .fleet_controller import PROJECTS_DIR

    control = Path(control_root)
    return {key: control / PROJECTS_DIR / key / "runtime" for key in keys}


__all__ = [
    "HEALTH_NAME",
    "INDEX_NAME",
    "OUTBOX_STATE_NAME",
    "STALE_AFTER_S",
    "STATES",
    "aggregate",
    "project_row",
    "render_table",
    "runtime_paths",
]
