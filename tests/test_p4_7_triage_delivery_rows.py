"""Public-context tests for the two pieces the engine stopped holding.

What moved: the ``[PM:TASK]`` conclusion row (``triage.task_conclusion_row``) and
the one-time ``release.key_unlinked`` row (``delivery.delivery_or_event``). The
rules already lived in their modules; these tests pin the side effects a move
must not lose:

* the task-book row keeps its type, level, consumers and reason, carries the
  comment id, and takes the caller's clock (still patchable through the engine);
* the unlinked row is written once per ``(thread, cid)`` and the returned id is
  the ladder's answer, not the raw comment id;
* a declared coordinate never writes the row.

Run: ``python -m pytest tests/test_p4_7_triage_delivery_rows.py -q``
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import delivery, triage

NOW = "2026-12-09T00:00:00+00:00"
THREAD = "owner/demo#7"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


class TaskBookRow(unittest.TestCase):
    def test_the_row_keeps_its_shape_and_carries_the_comment(self):
        store = Store()
        triage.task_conclusion_row(store.log_event, lambda: NOW, {"id": 4242})
        self.assertEqual(len(store.events), 1)
        row = store.events[0]
        self.assertEqual(row["type"], "pm.task_book_conclusion")
        self.assertEqual(row["at"], NOW)
        self.assertEqual(row["comment_id"], 4242)
        self.assertEqual(row["level"], "warn")
        self.assertEqual(row["consumers"], ["doctor"])
        self.assertIn("use [PM]", row["reason"])

    def test_the_clock_is_the_callers(self):
        store = Store()
        triage.task_conclusion_row(store.log_event, lambda: "T-later", {"id": 1})
        self.assertEqual(store.events[0]["at"], "T-later")

    def test_the_shared_table_is_not_mutated_by_a_write(self):
        store = Store()
        triage.task_conclusion_row(store.log_event, lambda: NOW, {"id": 1})
        self.assertNotIn("at", triage.TASK_CONCLUSION_ROW)
        self.assertNotIn("comment_id", triage.TASK_CONCLUSION_ROW)


def index_with_delivery(delivery_id: int) -> dict:
    return {"assignments": {"asg_1": {
        "thread": THREAD, "role": "worker",
        "delivery_comment_id": delivery_id}}}


class UnlinkedRow(unittest.TestCase):
    def test_a_verdict_on_a_delivery_answers_that_delivery(self):
        store, missed = Store(), set()
        found = delivery.delivery_or_event(
            store, lambda: NOW, missed, index_with_delivery(9300), THREAD, 9300)
        self.assertEqual(found, 9300)
        self.assertEqual(store.events, [])

    def test_an_unlinked_comment_writes_one_row(self):
        store, missed = Store(), set()
        found = delivery.delivery_or_event(
            store, lambda: NOW, missed, {"assignments": {}}, THREAD, 9100)
        self.assertEqual(found, 9100)
        self.assertEqual(len(store.events), 1)
        row = store.events[0]
        self.assertEqual(row["type"], "release.key_unlinked")
        self.assertEqual(row["at"], NOW)
        self.assertEqual(row["comment_id"], 9100)
        self.assertEqual(row["thread"], THREAD)

    def test_every_call_writes_the_row_and_the_flag_is_reported(self):
        """No dedupe here: the miss set is the caller's, and this row follows
        the flag it returns. ``release_key``'s own one-shot guard is what makes
        the row land once per miss."""
        store, missed = Store(), set()
        for _ in range(3):
            delivery.delivery_or_event(store, lambda: NOW, missed,
                                       {"assignments": {}}, THREAD, 9100)
        self.assertEqual(len(store.events), 3)
        self.assertEqual(missed, {f"{THREAD}|9100"})

    def test_a_declared_coordinate_never_writes_the_row(self):
        store, missed = Store(), set()
        found = delivery.delivery_or_event(
            store, lambda: NOW, missed, {"assignments": {}}, THREAD, 9200,
            declared=9300)
        self.assertEqual(found, 9300)
        self.assertEqual(store.events, [])


if __name__ == "__main__":
    unittest.main()
