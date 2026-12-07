"""Leaving the ``close_reconcile`` hold: the three fields that say "back at work".

Why this module exists (``worker.md`` §3.1 / §3.1.1, #210 r2): the helper is a
pure function over a record - it reads no host state - so it does not belong in
``assignments.py``, which is a historical over-300 file. Moving it here is what
keeps the state machine's own file from growing for a five-line rule.

The rule it encodes is not obvious, and getting it wrong is silent:
``close_reconcile`` rows carry the archive stamp the release pass wrote
(``archived_at``, plus a tombstone with ``archived: True``).
:func:`super_agent.engine_parts.closeout.open_now` reads ``archived_at`` **first**,
so a row that keeps it is "ended" whatever its ``status`` says - the ledger and
the state would disagree, and the close-out scan would skip the reopened work.
So leaving the hold clears the stamp, and only the stamp.

What stays: ``review_readings`` (history of what each QA comment said),
``delivery_cids`` (the delivery history) and ``qa_verdict`` - the caller writes
those, right after, and clearing them here would destroy the evidence the next
verdict is compared against.
"""
from __future__ import annotations

#: Fields that belong to the archive stamp and nothing else.
_STAMP_FIELDS = ("archived_at", "closed_out_at", "archived_reason")

#: Tombstone keys the archive pass writes; they follow the stamp out.
_ARCHIVE_KEYS = ("archived", "read_back")


def leave_hold(assignment: dict, *, now: str) -> None:
    """Set ``status=working`` and drop the archive stamp (#210).

    ``now`` is passed in rather than imported: this module has no clock, the
    same way :mod:`super_agent.engine_parts.closeout` takes its timestamp.
    """
    assignment["status"] = "working"
    assignment["updated_at"] = now
    for key in _STAMP_FIELDS:
        assignment.pop(key, None)
    tomb = assignment.get("tombstone")
    if isinstance(tomb, dict):
        assignment["tombstone"] = {k: v for k, v in tomb.items()
                                   if k not in _ARCHIVE_KEYS}
