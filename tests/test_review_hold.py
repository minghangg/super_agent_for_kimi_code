"""``engine_parts.review_hold``: what leaving the hold must and must not clear.

Why a test file (``worker.md`` §3.2, #210 r3 P2): the module was extracted so the
state machine's own file could stop growing, and §3.2 says a one-function module
needs its own test to justify existing. It is also the only place where the two
halves of the rule can be pinned side by side:

* the **archive stamp** must go - ``closeout.open_now`` reads ``archived_at``
  first, so a row that keeps it is "ended" whatever its ``status`` says;
* the **QA verdict** must go - ``assignments.qa_gate`` answers from that field
  alone, so a row that keeps the old ``pass`` can still be completed with code
  nobody reviewed (QA 7483907013 §2, the P0 this file was written for).

What must **stay** is the evidence the next verdict is compared against:
``review_readings`` and ``delivery_cids``.

Run: ``python -m pytest tests/test_review_hold.py -q``
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import review_hold

NOW = "2026-12-07T00:00:00+00:00"


def held(**over) -> dict:
    """A ``close_reconcile`` row as the release pass leaves it."""
    rec = {
        "id": "asg_1_worker_1", "thread": "owner/demo#1", "issue": 1,
        "role": "worker", "status": "close_reconcile", "qa_verdict": "pass",
        "delivery_comment_id": 9001, "delivery_cids": [9001],
        "review_comment_id": 9100, "last_review_comment_id": 9100,
        "review_readings": {"9100": "pass"},
        "archived_at": "2026-12-06T00:00:00+00:00",
        "closed_out_at": "2026-12-06T00:00:00+00:00",
        "archived_reason": "issue closed",
        "tombstone": {"archived": True, "read_back": True, "cid": 9001,
                      "attempt": 1},
    }
    rec.update(over)
    return rec


class LeavesTheHold(unittest.TestCase):
    def test_status_goes_back_to_working(self):
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertEqual(rec["status"], "working")
        self.assertEqual(rec["updated_at"], NOW)

    def test_the_archive_stamp_goes(self):
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        for key in ("archived_at", "closed_out_at", "archived_reason"):
            self.assertNotIn(key, rec)
        self.assertNotIn("archived", rec["tombstone"])
        self.assertNotIn("read_back", rec["tombstone"])

    def test_the_qa_verdict_goes_empty_not_rejected(self):
        """Nothing has judged the new code; "rejected" would claim it had."""
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertEqual(rec["qa_verdict"], "")

    def test_the_gate_and_the_work_counts_agree(self):
        from super_agent import assignments as asg
        from super_agent.engine_parts import closeout
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertFalse(asg.qa_gate(rec)[0])
        self.assertTrue(closeout.open_now(rec, asg.ACTIVE_STATES))


class KeepsTheEvidence(unittest.TestCase):
    def test_delivery_history_stays(self):
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertEqual(rec["delivery_cids"], [9001])
        self.assertEqual(rec["delivery_comment_id"], 9001)

    def test_review_readings_stay(self):
        """The next verdict is compared against them; clearing loses the edit."""
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertEqual(rec["review_readings"], {"9100": "pass"})

    def test_the_tombstone_keeps_its_identity_fields(self):
        rec = held()
        review_hold.leave_hold(rec, now=NOW)
        self.assertEqual(rec["tombstone"].get("cid"), 9001)
        self.assertEqual(rec["tombstone"].get("attempt"), 1)

    def test_a_record_without_a_tombstone_is_fine(self):
        rec = held()
        rec.pop("tombstone")
        review_hold.leave_hold(rec, now=NOW)
        self.assertNotIn("tombstone", rec)


if __name__ == "__main__":
    unittest.main()
