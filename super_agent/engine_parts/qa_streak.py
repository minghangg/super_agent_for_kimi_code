"""How many QA verdicts an assignment has taken, and how many rejected in a row.

Why this module exists (#169): three different readers now ask about the same
history and must answer with the same number -

* the QA frame says "which QA is this", so the PM can tell a first return from
  a second one (``review_routes._route_review``);
* the arbitration frame fires on the second, fourth, sixth consecutive reject
  (``review_routes._maybe_arbitrate_review``);
* the PM router refuses to dispatch a worker once the streak reaches two
  (``pm_router.next_route``), which is what makes the PM stop at all.

A second copy of the walk would let the router and the engine disagree about the
one fact the whole change is built on, which is exactly the "two sources" this
repository refuses. Keeping the count here also keeps ``review_routes.py`` at its
size: it is a pure function over a plain record, so it costs nothing to move.

``review_readings`` is ``{cid: verdict}``, written by
:func:`super_agent.assignments.on_review` when a verdict is **applied**. Replays
and refusals never write it, so the count is "verdicts this issue has taken",
not "QA comments seen".
"""
from __future__ import annotations

READINGS = "review_readings"


def _ordered(assignment) -> list[str]:
    """The recorded verdicts, oldest first. Unreadable ids are skipped.

    ``review_readings`` is a plain dict in a file a person may edit, so an id
    that is not a number must not take down the round that is counting. A
    record that is **not a dict at all** is the same class of damage and answers
    the same way (empty), which is what the docstring of every caller promises
    and what #169 QA P2-3 measured it did not do.
    """
    if not isinstance(assignment, dict):
        return []
    table = assignment.get(READINGS)
    if not isinstance(table, dict):
        return []
    rows = []
    for raw_cid, verdict in table.items():
        try:
            rows.append((int(raw_cid), str(verdict or "")))
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item[0])
    return [verdict for _, verdict in rows]


def qa_round(assignment: dict) -> int:
    """How many QA verdicts this assignment has taken (0 when unreadable).

    Empty readings are counted: an unreadable conclusion still *was* a QA
    round, and the PM's "how many times has QA looked" is answered by it.
    """
    return len(_ordered(assignment))


def qa_reject_streak(assignment: dict) -> int:
    """Consecutive ``reject`` verdicts at the end of the recorded history.

    Any other reading - a pass, or an unreadable verdict - ends the run. An
    unreadable verdict is not a reject: counting it would stop the PM on QA
    output the engine could not even read.
    """
    streak = 0
    for verdict in reversed(_ordered(assignment)):
        if verdict != "reject":
            break
        streak += 1
    return streak


def streak_for(index: dict, assignment_id: str) -> int:
    """The streak recorded on ``assignment_id`` (0 when it has no record).

    The PM router holds a packet, and the packet names the Assignment it is
    about to dispatch - so the lookup is exact, never "the newest one". An id
    with no record answers 0: refusing to dispatch on a missing record would
    stop work for a state problem, and the arbitration frame is still the
    supervisor's copy of the same fact.
    """
    if not isinstance(index, dict):
        return 0
    rec = (index.get("assignments") or {}).get(str(assignment_id or ""))
    return qa_reject_streak(rec) if isinstance(rec, dict) else 0
