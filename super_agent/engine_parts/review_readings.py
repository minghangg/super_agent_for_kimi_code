"""How a review comment was read last time: ``{cid: verdict}`` on a record.

Why this module exists (#210 r2, ``worker.md`` §3.1.1): these four helpers are
pure functions over a plain dict - they never touch the host object - and they
were the only part of ``assignments.py`` that could leave without moving the
state machine with them. ``assignments.py`` is a historical over-300 file, so
the fix that added ``close_reconcile`` handling had to take a block out with it.

The table answers one question: **was this comment edited in place?** A QA fixes
its wording with ``gh issue comment --edit``, which does not move the comment id,
so "did this comment change" cannot be answered from ordering. It has to be
answered from what the comment said last time - and that is this table.

``engine_parts.qa_streak`` reads the same field to count QA rounds, and it keeps
its own reader on purpose: it answers "how many verdicts", not "did this one
change", and a shared reader would let one question drag the other's rules along.
"""
from __future__ import annotations

#: The field name. Also read by :mod:`super_agent.engine_parts.qa_streak`.
READINGS = "review_readings"


def readings(assignment: dict) -> dict:
    """The table itself, created in place when missing or damaged."""
    table = assignment.get(READINGS)
    if not isinstance(table, dict):
        table = assignment[READINGS] = {}
    return table


def reading_of(assignment: dict, review_cid) -> str | None:
    """The verdict this comment read last time, or ``None`` if never read."""
    table = assignment.get(READINGS)
    if not isinstance(table, dict):
        return None
    try:
        key = str(int(review_cid))
    except (TypeError, ValueError):
        return None
    value = table.get(key)
    return None if value is None else str(value)


def remember_reading(assignment: dict, review_cid, verdict: str) -> None:
    """Record what this comment said, so a later edit is recognisable."""
    try:
        key = str(int(review_cid))
    except (TypeError, ValueError):
        return
    readings(assignment)[key] = str(verdict or "")


def is_edited(assignment: dict, review_cid, verdict: str) -> bool:
    """Is this the same comment, read differently than last time?

    An edit is **the same comment id with a different reading**. Anything else
    - a new id, an unreadable line both times, a byte-identical replay - is not
    an edit, so the replay guard still short-circuits it.
    """
    previous = reading_of(assignment, review_cid)
    return previous is not None and previous != str(verdict or "")
