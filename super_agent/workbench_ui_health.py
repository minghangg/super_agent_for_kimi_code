"""The ``/health`` answer: is the engine alive, who is on it, when did it rotate (#150 C1–C4).

Why this module exists
----------------------
The page answered "what is this deployment" and "what needs me". Neither answers
「引擎还活着吗、进程跑的是哪一版代码、配置改了有没有重启、会话还认不认、上次换血
是什么水位」. This module answers those four, and every one of them is read from a
file the engine already writes.

**This half is C1 plus the assembly.** C1 is the engine block, and its whole
value is one comparison: on 2026-11-29 an engine started at 01:42 kept serving a
config edited at 04:06, every delivery was refused for hours, and nothing on any
page showed the two timestamps side by side. ``commit`` (the running code's
``HEAD`` against this checkout's) and ``config`` (the newer config mtime against
the process start) are those two comparisons; both are facts
:func:`super_agent.workbench_ui_view.engine` does not carry, and both are derived
from it rather than re-derived beside it.

C2–C4 live in :mod:`super_agent.workbench_ui_health_files`: they share one shape
(「一个运行态文件 → 行」) and one failure mode (a missing file must read as
「未读到」, never as a zero), which is a different subject from "is the process
running the code it thinks it is".

Two rules decide the shape of everything below.

**A missing file is「未读到」, never a zero.** Criterion 5 of #150 is this clause:
an absent ``health.json`` must not render as ``pid 0``. The engine block carries
``found``/``problem`` and ``level="unknown"`` for exactly that reason.

**Nothing here writes, and nothing here guesses.** Paths come from
:func:`super_agent.workbench_ui_config.runtime_dirs` — the same candidate order
the health snapshot, the ledger and the delivery alert use — so this page cannot
describe a different deployment from the ones beside it.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from . import timefmt, workbench_ui_config, workbench_ui_view
from . import workbench_ui_health_files as files_mod
from .engine_parts import probes

#: 重设计 §8's stale line for ``last_loop_at``, taken from the one module that
#: defines it rather than spelled again: the overview page and this one must not
#: disagree about when a heartbeat is old.
HEARTBEAT_STALE_S = workbench_ui_view.HEARTBEAT_STALE_S

#: Re-exported so a caller reads the whole page's vocabulary from one module;
#: the names themselves belong to the module that reads their files.
HEARTBEAT_NAMES = files_mod.HEARTBEAT_NAMES

#: How long a ``git rev-parse`` answer is reused. ``subprocess`` is not free on
#: Windows (~50 ms measured) and the page is re-inspected per request, so without
#: a cache every refresh pays it. 60 s is short enough that a checkout switched
#: between two branches shows up within a minute.
HEAD_TTL_S = 60.0

_HEAD_CACHE: dict[str, tuple[float, str]] = {}


def health_view(insp: dict) -> dict:
    """Everything ``/health`` shows; never raises, never writes."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    engine = workbench_ui_view.engine(root, doc, cfg, problem)
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(root),
        "engine": engine_block(root, ev, engine),
        "sessions": files_mod.sessions(root, doc, cfg),
        "rotations": files_mod.rotations(root, doc, cfg),
        "heartbeats": files_mod.heartbeats(root, doc, cfg, engine.get("pid")),
    }


# ---------------------------------------------------------------------- C1 engine
def engine_block(root: Path, ev: dict, engine: dict) -> dict:
    """The engine view plus the two facts C1 adds, and the one colour verdict.

    ``level`` is computed **here** and only rendered elsewhere: a page that
    decides "is this red" from three fields is a second rule, and the three
    fields already live in one dict.
    """
    out = dict(engine)
    out["commit"] = commit_check(str(engine.get("code_commit") or ""))
    out["config"] = config_state(root, ev, engine.get("started_at_utc"))
    out["level"] = engine_level(engine, out["config"], out["commit"])
    return out


def commit_check(running: str) -> dict:
    """``{head, comparison, hint}`` for the commit the process recorded.

    ``comparison`` is ``match`` / ``different`` / ``unavailable``. The third one
    is a first-class answer, not an error: a checkout without ``git`` on the PATH
    still runs, and a page that raised there could not be used to see why. The
    hint says which of the two halves is missing.
    """
    head = live_head()
    if not head:
        return {"head": "", "comparison": "unavailable",
                "hint": "读不到 git HEAD（没有 git 命令，或这个目录不是仓库）：无法判断代码是否过期"}
    if not running:
        return {"head": head, "comparison": "unavailable",
                "hint": "health.json 没记 code_commit：无法判断进程跑的是哪一版"}
    same = running == head or head.startswith(running) or running.startswith(head)
    return {"head": head, "comparison": "match" if same else "different",
            "hint": "" if same else "进程跑的不是当前 HEAD：改过的代码还没生效"}


def live_head(*, clock=time.monotonic) -> str:
    """This checkout's short HEAD, reused for :data:`HEAD_TTL_S` seconds."""
    now = clock()
    cached = _HEAD_CACHE.get("head")
    if cached is not None and now - cached[0] < HEAD_TTL_S:
        return cached[1]
    head = probes.current_head()
    _HEAD_CACHE["head"] = (now, head)
    return head


def config_state(root: Path, ev: dict, started_at_utc) -> dict:
    """The newest config mtime against the process's start, ``restart_pending``.

    Both candidate files are resolved rather than spelled: the document's own
    path comes from ``inspect``'s evidence, and ``engine.json`` sits at the
    workbench root (:data:`super_agent.workbench_layout.FLOORS`). The answer is
    the **newer** of the two, because an operator who edits either one has to
    restart for it to take effect.
    """
    candidates = []
    declared = str(ev.get("config_path") or "")
    if declared:
        candidates.append(Path(declared))
    candidates.append(Path(root) / "engine.json")
    newest, newest_path = None, ""
    for path in candidates:
        try:
            moment = path.stat().st_mtime
        except OSError:
            continue
        if newest is None or moment > newest:
            newest, newest_path = moment, str(path)
    if newest is None:
        return {"path": "", "mtime": "", "restart_pending": None,
                "problem": "读不到配置文件的 mtime：无法判断改了有没有重启"}
    started = _epoch(started_at_utc)
    pending = None if started is None else newest > started
    return {
        "path": workbench_ui_config.relative_to_root(newest_path, root),
        "mtime": timefmt.epoch(newest),
        "restart_pending": pending,
        "problem": "" if started is not None else
                   "health.json 没有可解析的 started_at：无法判断改了有没有重启",
    }


def engine_level(engine: dict, config: dict, commit: dict) -> str:
    """``bad`` / ``warn`` / ``ok`` / ``unknown`` — the one colour for the block.

    Order matters and is the ticket's: ``degraded=true`` is red whatever else is
    true (criterion 2), then ``last_loop_at`` older than five minutes is red
    **regardless of** ``running`` (criterion 3 — a crashed engine leaves
    ``running: true`` behind), then a newer config file is yellow (criterion 4).

    An unreadable mtime is ``warn``, not ``ok``: "cannot tell whether it needs a
    restart" is not "it does not", and painting it green is the same lie as a
    zero for a missing file.
    """
    if not engine.get("found"):
        return "unknown"
    if engine.get("degraded"):
        return "bad"
    age = engine.get("last_loop_age_s")
    if age is None or float(age) > HEARTBEAT_STALE_S:
        return "bad"
    if config.get("restart_pending") is not False:
        return "warn"
    if (commit or {}).get("comparison") == "different":
        return "warn"
    return "ok"


def _epoch(stamp) -> float | None:
    """UTC ISO -> epoch seconds, or ``None`` when it does not parse."""
    text = str(stamp or "")
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


__all__ = [
    "HEAD_TTL_S",
    "HEARTBEAT_STALE_S",
    "commit_check",
    "config_state",
    "engine_block",
    "engine_level",
    "health_view",
    "live_head",
]
