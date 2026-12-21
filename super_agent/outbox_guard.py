"""Why ``outbox_state.json`` cannot be used, and what a reader may do about it.

``outbox_state.json`` is the only record of actions that may already have
reached the outside world (``prepared``/``in_flight``/``uncertain``/
``reconcile``/``waiting_person``) and of the per-action attempt counter that
enforces at-most-once. None of that is in the event log, so a read that fails
must never be answered with ``actions={}``: the empty state says "nothing was
ever dispatched", which is exactly the wrong answer, and the next round would
send a second copy.

Three cases, kept apart:

* **missing** - a genuinely fresh root. The empty state is legal *here* and
  only here, because there is no file that could hold an unfinished action.
* **transient** - the OS refused the read for now (``PermissionError``, a
  sharing violation). The bytes are the only copy: retried a few times, then
  reported, and the file is left exactly as it is.
* **corrupt** - the bytes are not a usable state (bad JSON, a top-level list,
  ``actions``/``attempts`` of the wrong shape). Reported, never rewritten,
  never auto-quarantined: recovery is a person's explicit act.

:func:`load` is the single gate. Every entry point that reads the state to
decide whether an action may run (``Store.load_outbox_state``,
``action_attempted``, ``begin_action``, ``recover_outbox``) and every entry
point that writes it (``save_outbox_state``) goes through it, so a fault
cannot be observed on one path and folded away on another.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

#: The file is not there: a fresh root, the one legal empty state.
MISSING = "missing"
#: The OS refused the read for now (``PermissionError`` and friends).
TRANSIENT = "transient"
#: The bytes or their structure are unusable: damaged, not busy.
CORRUPT = "corrupt"

#: Retries for a transient refusal, and the gap between them. Same budget as
#: :mod:`super_agent.index_guard`: a short lock (one round boundary) clears,
#: a permanent one is reported either way.
ATTEMPTS = 3
DELAY_S = 0.2


class OutboxRefused(RuntimeError):
    """``outbox_state.json`` cannot be trusted, so nothing may act on it.

    ``kind`` is one of :data:`TRANSIENT` / :data:`CORRUPT` (never ``MISSING``:
    a fresh root is not a fault). ``path`` and ``reason`` carry the file and
    the actual error, so a health line and a refusal message both name what is
    broken instead of saying "unreadable".
    """

    def __init__(self, kind: str, path: str | Path, reason: str = "") -> None:
        self.kind = str(kind)
        self.path = Path(path)
        self.reason = str(reason)
        if self.kind == TRANSIENT:
            detail = (f"{self.path} 暂时读不到（{self.reason or 'OSError'}）；"
                      "原文件保留，未完成动作既不会写回也不会重发。"
                      "等占用解除后重试。")
        else:
            detail = (f"{self.path} 不可用（{self.reason or '内容或结构非法'}）；"
                      "原文件按原字节保留，未自动隔离、未接受空状态。"
                      "请人工修复或从备份恢复该文件后重试。")
        super().__init__(detail)


def empty_state() -> dict:
    """The state a *fresh* root starts with. Only :data:`MISSING` may use it."""
    return {"version": 1, "actions": {}, "attempts": {}}


def _structure_problem(data) -> str:
    """Why ``data`` is not a usable state, or ``""`` when it is.

    Only shape is checked: ``actions`` and ``attempts`` must be objects, and
    every action record must be an object. A record of the wrong type would
    make every reader fail later, far from the file that caused it.
    """
    if not isinstance(data, dict):
        return f"top-level is {type(data).__name__}, not an object"
    actions = data.get("actions", {})
    if not isinstance(actions, dict):
        return f"actions is {type(actions).__name__}, not an object"
    for aid, rec in actions.items():
        if not isinstance(rec, dict):
            return f"actions[{aid!r}] is {type(rec).__name__}, not an object"
    attempts = data.get("attempts", {})
    if not isinstance(attempts, dict):
        return f"attempts is {type(attempts).__name__}, not an object"
    return ""


def validate(data) -> dict:
    """Return ``data`` with defaults filled, or raise :class:`OutboxRefused`.

    Used by the write path too: what this module refuses to *read* must not be
    written either, or the next process inherits the same fault. The raised
    error carries no path (the caller knows which file it is about); the
    caller re-raises with its own path when it needs one.
    """
    problem = _structure_problem(data)
    if problem:
        raise OutboxRefused(CORRUPT, "", problem)
    data.setdefault("version", 1)
    data.setdefault("actions", {})
    data.setdefault("attempts", {})
    return data


def read(path: Path, *, attempts: int | None = None,
         delay_s: float | None = None,
         sleep=time.sleep) -> tuple[dict | None, str, str]:
    """Read the state, retrying a transient refusal.

    Returns ``(data, kind, error)``: ``data`` is the parsed object with its
    structure checked, or ``None`` with ``kind`` naming why. A transient fault
    that survives every attempt carries its **last** error, so the refusal
    names what the OS actually said.
    """
    path = Path(path)
    tries = max(1, int(ATTEMPTS if attempts is None else attempts))
    gap = float(DELAY_S if delay_s is None else delay_s)
    error = ""
    for attempt in range(tries):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None, MISSING, ""
        except ValueError as exc:
            return None, CORRUPT, f"{type(exc).__name__}: {exc}"
        except OSError as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < tries:
                sleep(gap)
            continue
        problem = _structure_problem(data)
        if problem:
            return None, CORRUPT, problem
        return data, "", ""
    return None, TRANSIENT, error


def load(path: Path, **kw) -> dict:
    """The state, or :class:`OutboxRefused`. Never an empty state on a fault."""
    path = Path(path)
    data, kind, error = read(path, **kw)
    if kind == MISSING:
        return empty_state()
    if kind:
        raise OutboxRefused(kind, path, error)
    return validate(data)


def problem(path: Path, **kw) -> str:
    """Why ``path`` cannot be used right now, or ``""`` when it can.

    Pure read: no write, no quarantine. A missing file is ``""`` (fresh root),
    so a health line reports a fault only where there is one. A fault carries
    the **file** and the reason, because a health line that says only
    ``JSONDecodeError`` does not tell a person which file to repair.
    """
    path = Path(path)
    data, kind, error = read(path, **kw)
    if kind == MISSING:
        return ""
    if kind:
        return f"{path} ({kind}): {error}"
    return _structure_problem(data)


__all__ = [
    "ATTEMPTS",
    "CORRUPT",
    "DELAY_S",
    "MISSING",
    "TRANSIENT",
    "OutboxRefused",
    "empty_state",
    "load",
    "problem",
    "read",
    "validate",
]
