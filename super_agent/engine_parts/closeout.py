"""Which threads a closed Issue still owes an ending (ISS-195).

Why this module exists
----------------------
Closing an Issue is the supervisor's act; ending the ledger rows is the
engine's. Those were separate, and only the first one happened: ``issue_cli
close`` archived the sessions it could find in ``issue_sessions.json`` and
printed 「跳过归档」 for every thread it could not register there, while the
rows kept ``status=working`` with an empty ``archived_at`` forever. Measured on
the live index (2026-12-03): 107 non-terminal rows on 57 closed Issues, 93 of
them on threads that never had a held row at all.

Where the line is drawn
-----------------------
This module ends **only the rows the QA gate will never move**: a QA
assignment carries the verdict *about* work and has no ``qa_verdict`` of its
own, so ``assignments.complete`` refuses it by design, and a rejected QA row is
refused on purpose. Those get ``archived_at`` and keep their status - the
status is evidence of how far the thread got.

A row that **can** be completed is left to :mod:`super_agent.engine_parts.close`:
completing one needs the four conditions in two rounds, and short-circuiting
that here is exactly the fake completion that module exists to prevent. The
same safety conditions still bound the archival stamp, minus the registration
one: a stale ``issue_sessions.json`` entry must not hold a closed thread (that
was the second half of ISS-195), but a live session or a running task must.

Nothing here touches the network or the store: the caller hands in the readers
and writers it owns, the same shape :mod:`super_agent.engine_parts.close` uses.
"""
from __future__ import annotations

#: Rows that still owe an ending. ``completed``/``cancelled`` already ended,
#: and an already-stamped row is not work no matter what its status says.
OPEN_STATUSES = (
    "queued", "working", "waiting_review", "waiting_release",
    "close_reconcile", "blocked", "waiting_person", "waiting_requirement",
)

#: Held states: the close reconciliation owns these, so this module never
#: touches them. They are the rows that still have a chance to be ``completed``.
HELD = ("waiting_release", "close_reconcile")


def pending_threads(index: dict) -> dict[str, int]:
    """``thread -> issue number`` for every thread that still owes an ending.

    A row with no issue number cannot be checked, so it is skipped rather than
    guessed at: the thread half of the key would name the repository, not the
    number, and closing the wrong Issue is worse than leaving a row alone.
    """
    out: dict[str, int] = {}
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict):
            continue
        if str(rec.get("status") or "") not in OPEN_STATUSES:
            continue
        if str(rec.get("archived_at") or "").strip():
            continue
        thread = str(rec.get("thread") or "")
        try:
            issue = int(rec.get("issue"))
        except (TypeError, ValueError):
            continue
        if thread:
            out.setdefault(thread, issue)
    return out


def due(index: dict, *, issue_state, limit: int) -> list[tuple[str, int]]:
    """``[(thread, issue)]`` whose Issue is proved closed, stable order.

    ``issue_state`` is a callable taking the number: the caller owns the probe
    and its memo, because "closed" is the one answer that may be remembered for
    the life of the process (:mod:`super_agent.engine_parts.issue_state`).

    ``limit`` bounds the **probes**, not the results. Reading an Issue state is
    a live request, and the measured ledger had 58 Issues with rows still open
    (2026-12-03); probing all of them every round to end a handful would be a
    steady cost with no ceiling. One probe per issue, and it stops as soon as
    ``limit`` threads are due - the rest are picked up by later rounds.
    """
    found: list[tuple[str, int]] = []
    probed: dict[int, str] = {}
    for thread, issue in sorted(pending_threads(index).items()):
        if limit > 0 and len(found) >= limit:
            break
        if issue not in probed:
            probed[issue] = str(issue_state(issue) or "")
        if probed[issue] == "closed":
            found.append((thread, issue))
    return found


def stampable(rec: dict, snap: dict) -> bool:
    """May this row's lifecycle be stamped ended, given one observed snapshot?

    Three of the four close conditions, and the registration one is dropped on
    purpose: an archived session cannot be delivered to, and its leftover entry
    in ``issue_sessions.json`` is history - letting it hold a closed thread is
    the loop ISS-195 found. A **live** session or a **running** task still
    blocks, because those are work that could still produce a delivery.

    Held rows are never stamped here: they have a completion path, and taking
    it away would hide the real state.
    """
    if str(rec.get("status") or "") in HELD:
        return False
    if not snap["conditions"]["issue_closed"]:
        return False
    if not snap["conditions"]["sid_archived"]:
        return False
    return bool(snap["conditions"]["no_running_task"])


def stamp(assignment: dict, *, now: str, reason: str = "") -> dict:
    """Stamp ``archived_at`` on a row whose Issue is closed. Idempotent.

    Deliberately **does not** touch ``status``: ``completed`` is written only
    through :func:`super_agent.assignments.qa_gate`, and a close-out must never
    fake a QA pass. The status stays as evidence of how far the thread got;
    :func:`super_agent.assignments.is_archived` is the question "does it still
    need work", and the answer is no.

    ``cancelled`` is left alone entirely: a cancelled row was ended on purpose
    and carries its own reason.
    """
    if str(assignment.get("status") or "") == "cancelled":
        return {"changed": False, "reason": "cancelled rows keep their own ending"}
    if is_archived(assignment):
        return {"changed": False, "reason": "already archived"}
    assignment["archived_at"] = now
    assignment["archived_reason"] = str(reason or "issue closed")
    assignment["updated_at"] = now
    return {"changed": True, "reason": assignment["archived_reason"]}


def settle(index: dict, thread: str, *, snap: dict, now: str, stamp, log) -> dict:
    """Stamp every non-held row of one proved-closed thread. Never completes.

    ``stamp`` is :func:`super_agent.assignments.archive_on_close`, passed in so
    this module never imports the state machine.

    Returns ``{"thread", "archived", "skipped"}`` and logs one row per ending,
    because a close-out that silently moves five rows is a close-out nobody can
    audit afterwards.
    """
    box: dict = {"thread": thread, "archived": [], "skipped": []}
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict) or str(rec.get("thread") or "") != thread:
            continue
        if str(rec.get("status") or "") not in OPEN_STATUSES:
            continue
        if str(rec.get("archived_at") or "").strip():
            continue
        aid = str(rec.get("id") or "")
        if not stampable(rec, snap):
            box["skipped"].append(aid)
            continue
        ended = stamp(rec, now=now, reason="issue closed")
        if not ended.get("changed"):
            box["skipped"].append(aid)
            continue
        box["archived"].append(aid)
        log({"type": "assignment.archived", "at": now, "thread": thread,
             "assignment": aid, "status": rec.get("status"),
             "reason": ended.get("reason") or ""})
    return box


def is_archived(assignment: dict) -> bool:
    """Has this row's lifecycle ended, whatever its ``status`` still says?

    ``archived_at`` is the close-out stamp, and it is the *only* field that
    answers "is this row finished" for a row whose status a gate will not move:
    a QA assignment carries no ``qa_verdict`` (it *is* the reviewer), so
    ``assignments.qa_gate`` refuses every write that would end it. Stamping the
    lifecycle without inventing a verdict is what lets a closed Issue stop
    looking like work in flight (ISS-195).
    """
    return bool(str((assignment or {}).get("archived_at") or "").strip())
