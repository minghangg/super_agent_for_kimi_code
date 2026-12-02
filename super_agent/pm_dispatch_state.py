"""The run record a PM dispatch leaves behind: five states and how to walk back.

Why this module exists (#166)
-----------------------------
The four-step chain (choose -> check -> bind -> dispatch) is one action with four
side effects of *increasing* cost, and the operator needs to know which ones have
already happened. That is a state machine, not a checklist: after ``bind`` a
session exists, after ``dispatch`` a frame is in flight and cannot be recalled.

Two properties this file carries, and both are counter-examples to "just do it":

* **the record survives the shell.** Each step is a separate command, possibly a
  separate process, so the state lives in a file beside the other session state
  (the declared runtime root, never a working directory). A step that cannot read
  its predecessor's record refuses instead of guessing where it stood.
* **walking back is graded, and never destructive.** ``created``/``checked`` cost
  nothing to undo, ``bound`` by reuse costs nothing, ``bound`` by creation owes
  an archive, ``dispatched`` owes an archive *and* says the frame is already
  sent. Nothing here deletes: an archive can be restored, a delete cannot, and
  the ledger row is what the next decision ("reuse or create?") reads.

The state file is written under the same lock discipline as the session maps by
being written by one process at a time per ``(project, issue, role)``; a second
writer for the same key is refused rather than merged, because two dispatches for
one position are two answers to one question.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

#: The five states, in order. A step may only move to its successor or back.
STEPS = ("created", "checked", "bound", "dispatched", "done")

#: What undoing a step costs. Keyed by the state being left.
BACK_COST = {
    "created": "no-op",
    "checked": "no-op",
    "bound": "archive-if-created",
    "dispatched": "archive-and-frame-sent",
    "done": "refuse",
}

#: Why a state may be missing: the caller has to be told which one it is.
RECORD_VERSION = 1


class StateError(RuntimeError):
    """The record cannot be used: wrong step, unreadable, or a conflicting writer."""


def state_dir(root: Path) -> Path:
    """``<runtime root>/pm_dispatch``; created on demand.

    Under the declared runtime root on purpose: this is session-side fact, and a
    copy in a working directory is one rm away from "was this ever bound?".
    """
    out = Path(root) / "pm_dispatch"
    out.mkdir(parents=True, exist_ok=True)
    return out


def state_path(root: Path, project: str, issue, role: str) -> Path:
    """One record per position. The name uses the same three facts the engine keys by."""
    return state_dir(root) / f"{_slug(project)}-{int(issue)}-{_slug(role)}.json"


def _slug(text: str) -> str:
    keep = [c if (c.isalnum() or c in "-_.") else "_" for c in str(text or "")]
    return "".join(keep).strip("_") or "unnamed"


def new_record(project: str, issue, role: str) -> dict:
    return {
        "version": RECORD_VERSION,
        "project": str(project),
        "issue": int(issue),
        "role": str(role),
        "step": "created",
        "created_at": _now(),
        "updated_at": _now(),
        "session": "",
        "session_created_here": False,
        "gate": {},
        "session_key": "",
        # (#185) Which chain this dispatch follows. ``""`` means "not decided
        # yet", which is what a record written before the field existed reads
        # as -- the next ``start`` fills it. ``packet`` carries the AT version
        # facts so a ``dispatch`` in a later process proves which revision it
        # sent, instead of re-reading a projection that may have moved.
        "flow": "",
        "packet": {},
        # (#185) Every step this record has completed, in order. ``step`` is
        # where it stands now; this is what "one command walked the whole
        # chain" has to be able to prove afterwards, since ``start --auto``
        # writes four states inside one process and only the last would
        # otherwise survive.
        "history": ["created"],
        "notes": [],
    }


def load(path: Path) -> dict:
    """Read one record. Absent is an error, not an empty record.

    An empty record would let ``dispatch`` run with no ``bind`` behind it, which
    is the one ordering the four steps exist to enforce.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise StateError(
            f"没有这一单的派单记录：{path}。先从 start 开始（不要跳过步骤）") from None
    except OSError as exc:
        raise StateError(f"读不出派单记录 {path}：{type(exc).__name__}: {exc}") from None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise StateError(f"派单记录不是合法 JSON：{path}：{exc}") from None
    if not isinstance(data, dict) or data.get("step") not in STEPS:
        raise StateError(f"派单记录结构不对：{path}（step={data.get('step')!r}）")
    # Records written before #185 carry neither field. Defaulting them here
    # (rather than at every reader) keeps "absent" and "empty" one answer: the
    # next ``start`` is what decides the chain, and a record that already says
    # ``"at"`` must not be read as standard by a step that forgot the field.
    data.setdefault("flow", "")
    if not isinstance(data.get("packet"), dict):
        data["packet"] = {}
    if not isinstance(data.get("history"), list):
        # Absent for every record written before #185. Reconstructed from
        # ``step`` so a resumed run prints the same trail as a new one instead
        # of an empty list beside a non-``created`` step.
        data["history"] = list(STEPS[:STEPS.index(data["step"]) + 1])
    return data


def save(path: Path, record: dict) -> None:
    """Write atomically: a half-written record reads as "step unknown" forever."""
    record["updated_at"] = _now()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def advance(record: dict, to: str) -> dict:
    """Move one step forward, or refuse. Forward-only by design.

    ``done`` is not reachable by ``advance``: it is what the engine's own events
    say, not something a scheduler declares about itself.
    """
    current = record["step"]
    if to not in STEPS:
        raise StateError(f"未知步骤 {to!r}（可用：{'/'.join(STEPS)}）")
    if STEPS.index(to) != STEPS.index(current) + 1:
        raise StateError(
            f"不能从 {current} 走到 {to}：每次只进一步，"
            f"下一步是 {_next_of(current)}；要退请用 back")
    record["step"] = to
    trail = record.setdefault("history", [])
    if to not in trail:
        trail.append(to)
    return record


def _next_of(step: str) -> str:
    i = STEPS.index(step)
    return STEPS[i + 1] if i + 1 < len(STEPS) else "（已到末步）"


def back_plan(record: dict, to: str) -> dict:
    """What undoing ``to`` costs, decided from the record and nothing else.

    Returns ``{"allowed": bool, "archive": bool, "reason": str}``. The archive
    decision is the whole point: a session this tool created must be archived on
    the way back (restorable), a session that already existed and was reused must
    be left alone -- archiving somebody else's live worker is not a rollback, it
    is an outage.

    ``session_created_here`` therefore gates **every** branch, including the
    ``dispatched`` one: being further along does not make a reused session ours
    to archive (QA 7309923077 P0-1 -- the dispatched branch used to bypass it,
    and a ``back`` from ``dispatched`` would archive a worker somebody else was
    running).
    """
    current = record["step"]
    if to not in STEPS:
        raise StateError(f"未知回退目标 {to!r}（可用：{'/'.join(STEPS)}）")
    if STEPS.index(to) >= STEPS.index(current):
        raise StateError(f"back 只能往回走：当前 {current}，目标是 {to}")
    if BACK_COST.get(current) == "refuse":
        raise StateError(f"{current} 不能回退：这一步已交出去，退回请找 supervisor")
    ours = bool(record.get("session")) and bool(record.get("session_created_here"))
    leaving_bound = current in ("bound", "dispatched")
    archive = ours and leaving_bound and to in ("created", "checked")
    sent = current == "dispatched"
    if archive:
        reason = f"{current} → {to}：会话是本工具建的，回退会归档它（可 restore）"
    elif record.get("session"):
        reason = f"{current} → {to}：无副作用（会话是复用的，不归档别人的活会话）"
    else:
        reason = f"{current} → {to}：无副作用"
    if sent:
        reason += "；**已发出的帧收不回**，对方可能已经在做"
    return {"allowed": True, "archive": archive, "reason": reason}


def forget_session(record: dict) -> dict:
    """Drop the claim on a session that was archived on the way back.

    An archived session takes no new turn, so a record that keeps pointing at it
    is a claim nothing can honour. #188 r3 P0-1 measured the consequence: the
    reuse branch bound the dead sid, ``session.bound`` named it, and the engine
    registered a live worker that could never receive a delivery -- the silent
    state #187 removed, one layer over.

    Called by ``back`` **after** the archive succeeded, never before: a failed
    archive leaves a live session, and forgetting it would lose the only handle
    on it.
    """
    record["session"] = ""
    record["session_created_here"] = False
    return record


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def open_or_create(root: Path, project: str, issue, role: str) -> tuple[dict, Path, bool]:
    """``(record, path, created)`` -- resume a run, or start one.

    Resuming rather than overwriting is the point: a PM that runs ``start`` again
    after a ``check`` must not silently drop back to ``created`` and lose the
    gate's answer, because the next step reads it.
    """
    path = state_path(root, project, issue, role)
    if path.is_file():
        return load(path), path, False
    record = new_record(project, issue, role)
    save(path, record)
    return record, path, True
