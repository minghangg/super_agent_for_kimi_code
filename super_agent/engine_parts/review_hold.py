"""Leaving the ``close_reconcile`` hold: the fields that say "back at work".

Why this module exists (``worker.md`` §3.1 / §3.1.1, #210 r2): the helper is a
pure function over a record - it reads no host state - so it does not belong in
``assignments.py``, which is a historical over-300 file.

**Two rules live here, and they are one rule seen from two sides: the hold's
evidence must not outlive the hold.** A ``close_reconcile`` row carries three
pieces of evidence that work stopped:

* the **archive stamp** the release pass wrote (``archived_at`` plus a tombstone
  with ``archived: True``). :func:`super_agent.engine_parts.closeout.open_now`
  reads ``archived_at`` **first**, so a row that keeps it is "ended" whatever its
  ``status`` says - the close-out scan would skip the reopened work;
* the **QA verdict**, ``pass``. :func:`super_agent.assignments.qa_gate` answers
  from that field alone, so a row that keeps it can still be ``complete``d, and
  a close-out can stamp it - with the *old* pass vouching for *new* code (#210
  r3 P0). ``complete()`` ignores ``status`` entirely, which is why changing the
  status alone fixed nothing.

What stays: ``review_readings`` (history of what each QA comment said) and
``delivery_cids`` (the delivery history) - the caller writes those right after,
and clearing them here would destroy the evidence the next verdict is compared
against.
"""
from __future__ import annotations

#: Fields that belong to the archive stamp and nothing else.
_STAMP_FIELDS = ("archived_at", "closed_out_at", "archived_reason")

#: Tombstone keys the archive pass writes; they follow the stamp out.
_ARCHIVE_KEYS = ("archived", "read_back")


def leave_hold(assignment: dict, *, now: str) -> None:
    """Set ``status=working`` and drop the evidence that the work stopped.

    ``now`` is passed in rather than imported: this module has no clock, the
    same way :mod:`super_agent.engine_parts.closeout` takes its timestamp.

    The verdict goes back to ``""``, not to ``"reject"``: nothing has judged the
    new code yet, and "rejected" would claim a review that never happened. An
    empty verdict is the state :func:`super_agent.assignments.qa_gate` refuses
    as "no qa pass recorded", which is exactly true.
    """
    assignment["status"] = "working"
    assignment["updated_at"] = now
    assignment["qa_verdict"] = ""
    for key in _STAMP_FIELDS:
        assignment.pop(key, None)
    tomb = assignment.get("tombstone")
    if isinstance(tomb, dict):
        assignment["tombstone"] = {k: v for k, v in tomb.items()
                                   if k not in _ARCHIVE_KEYS}
