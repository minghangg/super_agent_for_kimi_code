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


def ended(rec: dict) -> bool:
    """Has this row's lifecycle ended, by a stamp *or* by reaching a terminal state?"""
    if is_archived(rec):
        return True
    return str((rec or {}).get("status") or "") not in OPEN_STATUSES


def ended_threads(index: dict) -> dict[str, int]:
    """``thread -> issue number`` for threads with **no** row left owing an ending.

    A thread with one open row belongs to :func:`pending_threads` instead: it
    still needs a settle, and settling is the wider action. Keeping the two sets
    disjoint is what makes the second one safe to hand to a caller that only
    unbinds.
    """
    seen: dict[str, int | None] = {}
    open_thread: set[str] = set()
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict):
            continue
        thread = str(rec.get("thread") or "")
        if not thread:
            continue
        if not ended(rec):
            open_thread.add(thread)
            seen[thread] = None
            continue
        if thread in open_thread or isinstance(seen.get(thread), int):
            continue
        try:
            seen[thread] = int(rec.get("issue"))
        except (TypeError, ValueError):
            continue
    return {thread: number for thread, number in seen.items()
            if number is not None}


def stale(index: dict, *, retireable, issue_state, limit: int) -> list[tuple[str, int]]:
    """``[(thread, issue)]`` whose rows are ended but whose bindings are not.

    The gap ISS-195 and #196 left between them: #195 stamped the rows, #196
    taught ``issue_cli close`` to unbind, and a ledger older than both kept the
    registrations. ``pending_threads`` cannot see those threads - their rows are
    already ended - so ``cli closeout`` reported ``nothing to do`` while seven
    bindings stayed put and every round added another
    ``close_reconcile.blocked`` (measured 2026-12-03: 442-853 attempts each).

    ``retireable`` answers "does this thread still carry a role that may leave"
    and is asked **before** the Issue probe: a question answered from the local
    map must not cost a live request. ``issue_state`` and ``limit`` behave as in
    :func:`due` - the caller owns the probe and its memo, and the limit bounds
    probes rather than results.
    """
    found: list[tuple[str, int]] = []
    probed: dict[int, str] = {}
    for thread, issue in sorted(ended_threads(index).items()):
        if limit > 0 and len(found) >= limit:
            break
        if not retireable(thread):
            continue
        if issue not in probed:
            probed[issue] = str(issue_state(issue) or "")
        if probed[issue] == "closed":
            found.append((thread, issue))
    return found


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


def open_now(rec: dict, active_states) -> bool:
    """Does this row still need work? ``archived_at`` wins over ``status``.

    The one definition behind every in-flight count (page, backlog, reporter,
    config table, ``assignments.active_assignments``): a row whose lifecycle
    ended must not keep counting as work, whatever status a gate left on it.
    Counting the status alone showed five closed Issues as ``working`` for a day
    (ISS-195), and four separate copies of that rule is how they drifted apart.

    ``active_states`` is the caller's state table, passed in so this module does
    not import the state machine.
    """
    if is_archived(rec):
        return False
    return str((rec or {}).get("status") or "") in active_states


def stampable(rec: dict, snap: dict) -> bool:
    """May this row's lifecycle be stamped ended, given one observed snapshot?

    True when the row cannot be completed (so a stamp is the only honest
    ending) and the three provable conditions hold. A held row answers
    ``False``: it has a completion path, which :func:`settle` takes.
    """
    if str(rec.get("status") or "") in HELD:
        return False
    return provable(rec, snap)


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
    # A private marker beside it. ``archived_at`` alone cannot answer "did a
    # close-out end this row": the archive pass writes the same field when a
    # *session* is archived, on rows that still owe the two-round
    # reconciliation. A scan filter built on it skipped live work
    # (QA 7365193989), so the two facts get two fields.
    assignment["closed_out_at"] = now
    assignment["archived_reason"] = str(reason or "issue closed")
    assignment["updated_at"] = now
    return {"changed": True, "reason": assignment["archived_reason"]}


def ended_by_closeout(assignment: dict) -> bool:
    """Did a close-out end this row's lifecycle? A private marker, not ``status``.

    Used by the held-thread scan: a row ended this way keeps its status on
    purpose (it is the evidence of how far the thread got), so a status filter
    never drops it and it holds a scan slot forever.
    """
    return bool(str((assignment or {}).get("closed_out_at") or "").strip())


def settle(index: dict, thread: str, *, snap: dict, now: str, complete, stamp,
           log) -> dict:
    """End every open row of one proved-closed thread. Idempotent.

    Two endings, decided per row, and the split is the whole point of ISS-195:

    * a row the QA gate can move (a ``pass`` on record) goes through
      ``complete`` - ``waiting_release`` and ``close_reconcile`` are exactly
      those rows, and completing them is what the two-round reconciliation
      would eventually do anyway;
    * a row the gate can never move (a QA assignment has no verdict *about
      itself*; a rejected row is refused by design) gets ``archived_at`` from
      ``stamp`` and keeps its status.

    Neither path invents a QA verdict: the gate is asked, and ``stamp`` only
    records that the lifecycle ended.

    An earlier version refused held rows outright, which left ``close_reconcile``
    rows on a proved-closed Issue forever (QA 7364390140): the two-round
    reconciliation could not finish them either, because its
    ``binding_cleared`` condition needs a registration cleanup that no engine
    round performs. Both writers are injected so this module never imports the
    state machine.

    Returns ``{"thread", "completed", "archived", "skipped"}`` and logs one row
    per ending, because a close-out that silently moves five rows is a close-out
    nobody can audit afterwards.
    """
    box: dict = {"thread": thread, "completed": [], "archived": [], "skipped": []}
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict) or str(rec.get("thread") or "") != thread:
            continue
        if str(rec.get("status") or "") not in OPEN_STATUSES:
            continue
        if str(rec.get("archived_at") or "").strip():
            continue
        aid = str(rec.get("id") or "")
        if not provable(rec, snap):
            box["skipped"].append(aid)
            continue
        if str(rec.get("status") or "") in HELD:
            moved = complete(rec)
            if moved.get("changed"):
                box["completed"].append(aid)
                log({"type": "assignment.completed", "at": now, "thread": thread,
                     "assignment": aid, "reason": moved.get("reason") or "",
                     "by": "issue_closed"})
                continue
            # A gate refusal is *not* the end: the row keeps ``waiting_release``
            # and its thread stays in the scan, which is the contract the
            # existing suite pins (``Counterfact6``: a refused thread is not
            # done). Ending it here made the thread vanish from the
            # reconciliation and its record disappear.
            box["skipped"].append(aid)
            continue
        else:
            reason = "issue closed"
        ended = stamp(rec, now=now, reason=reason)
        if not ended.get("changed"):
            box["skipped"].append(aid)
            continue
        box["archived"].append(aid)
        log({"type": "assignment.archived", "at": now, "thread": thread,
             "assignment": aid, "status": rec.get("status"),
             "reason": ended.get("reason") or ""})
    return box


def split_rows(index: dict, thread: str) -> tuple[list[dict], list[dict]]:
    """``(held, behind)`` - rows with a completion path, and the rest.

    Held rows (``waiting_release`` / ``close_reconcile``) can still be
    ``completed`` when a QA pass is on record; every other open status cannot,
    so a stamp is the only honest ending for it. Reporting reads this split,
    and :func:`settle` decides per row rather than per thread.
    """
    held, behind = [], []
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict) or str(rec.get("thread") or "") != thread:
            continue
        status = str(rec.get("status") or "")
        if status not in OPEN_STATUSES:
            continue
        (held if status in HELD else behind).append(rec)
    return held, behind


def provable(rec: dict, snap: dict) -> bool:
    """Three of the four close conditions: closed, archived, idle.

    The registration one is dropped on purpose. An archived session cannot be
    delivered to, and its leftover entry in ``issue_sessions.json`` is history -
    letting it hold a closed thread is the 165-round loop ISS-195 measured. A
    **live** session or a **running** task still blocks, because those are work
    that could still produce a delivery.
    """
    if not snap["conditions"]["issue_closed"]:
        return False
    if not snap["conditions"]["sid_archived"]:
        return False
    return bool(snap["conditions"]["no_running_task"])
