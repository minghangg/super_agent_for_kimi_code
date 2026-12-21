"""Maintain person-facing rows and send at most one cooled-down notification.

Input: index rows, explicit clock/store/dispatch seams and the configured
cooldown. Output: changed flags and triage decisions. Failure: repeated rows are
updated rather than piled up; dispatch failures remain owned by the engine's
outbox. The engine owns persistence and dispatch; this module owns queue shape.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import needs


@dataclass(frozen=True)
class PersonQueueContext:
    store: object
    clock: Callable[[], float]
    cooldown_s: float
    dispatch: Callable[[dict], dict]
    now: Callable[[], str]
    append: Callable[[dict, str, dict], bool]


def append(index: dict, thread: str, row: dict, *,
           now: Callable[[], str]) -> bool:
    """Append one row unless the same ``(thread, cid, reason)`` already exists."""
    numbers = index.setdefault("issues", {}).setdefault(
        thread, {"state": "idle", "comments_seen": 0, "needs_person": []})
    rows = numbers.setdefault("needs_person", [])
    reason = str(row.get("reason") or "")
    cid = needs.cid_of(row)
    existing = next((entry for entry in rows
                     if cid is not None and needs.cid_of(entry) == cid
                     and str(entry.get("reason") or "") == reason), None)
    if existing is not None:
        existing["at"] = row.get("at") or now()
        if row.get("detail") is not None:
            existing["detail"] = row["detail"]
        return False
    rows.append(row)
    return True


def row_exists(index: dict, thread: str, cid) -> bool:
    """Return whether this thread already has any person row for the comment."""
    rows = ((index.get("issues") or {}).get(thread) or {}).get(
        "needs_person") or []
    wanted = needs.cid_of(cid)
    return wanted is not None and any(needs.cid_of(entry) == wanted
                                      for entry in rows)


def pm_row(index: dict, thread: str, cid, reason: str, detail: str, *,
           now: Callable[[], str]) -> None:
    """Create or update the current row for one ``(thread, reason)`` condition."""
    numbers = index.setdefault("issues", {}).setdefault(
        thread, {"state": "idle", "comments_seen": 0, "needs_person": []})
    rows = numbers.setdefault("needs_person", [])
    existing = next((row for row in rows
                     if str(row.get("reason") or "") == reason), None)
    if existing is not None:
        existing["at"] = now()
        existing["detail"] = detail
        existing["comment_id"] = cid
        return
    rows.append({"comment_id": cid, "at": now(), "reason": reason,
                 "detail": detail})


def cooldown_ok(issue_state: dict, kind: str, now: float,
                cooldown_s: float) -> bool:
    """A missing or malformed timestamp never suppresses the first alert."""
    last = (issue_state.get("cooldowns") or {}).get(kind)
    if not last:
        return True
    try:
        return (now - float(last)) >= cooldown_s
    except (TypeError, ValueError):
        return True


def mark_cooldown(issue_state: dict, kind: str, now: float) -> None:
    issue_state.setdefault("cooldowns", {})[kind] = now


def file(ctx: PersonQueueContext, index: dict, key: str, issue: int, cid,
         reason: str, rec: dict, summary: dict) -> bool:
    """File one visible row and send its notification only outside cooldown."""
    if row_exists(index, key, cid):
        return True
    if not ctx.append(index, key, {"comment_id": cid, "reason": reason,
                                   "at": ctx.now()}):
        return True
    summary["needs_person"] += 1
    now = ctx.clock()
    if cooldown_ok(rec, "needs_person", now, ctx.cooldown_s):
        mark_cooldown(rec, "needs_person", now)
        ctx.dispatch({"kind": "bus_inject", "event": "event.agent.needs_person",
                      "issue": issue,
                      "payload": {"issue": issue, "comment_id": cid,
                                  "reason": reason}})
    return False


__all__ = ["PersonQueueContext", "append", "cooldown_ok", "file",
           "mark_cooldown", "pm_row", "row_exists"]
