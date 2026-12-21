"""Public-context tests for delivery matching and waiting-review audit rows."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import delivery as processing

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def assignment(status="working"):
    return {"id": "a1", "thread": THREAD, "role": "worker", "status": status,
            "session_key": "wk-demo-12345678", "requirement_id": "req",
            "revision": 2, "requirement_hash": "sha256:" + "ab" * 32}


def delivery(marker="WK"):
    return {"name": "wk-demo-12345678", "marker": marker}


def context(store, **changes):
    values = {
        "store": store,
        "at_mode": lambda issue: False,
        "referenced_assignment": lambda *args: (None, "not used"),
        "route_assistant_delivery": lambda *args: {"dispatched": True},
        "record_waiting_review": lambda assignment: {"recorded": True},
        "now": lambda: NOW,
    }
    values.update(changes)
    return processing.DeliveryContext(**values)


class RecordWaitingReview(unittest.TestCase):
    def test_no_delivery_does_not_write(self):
        store = Store()
        result = processing.record_waiting_review(store, {"id": "a1"}, now=lambda: NOW)
        self.assertEqual(result, {"recorded": False, "reason": "no delivery recorded"})
        self.assertEqual(store.events, [])

    def test_requirement_evidence_is_logged_once_per_delivery(self):
        store = Store()
        row = assignment()
        row.update(delivery_comment_id=91, approval_ref="comment-88")
        first = processing.record_waiting_review(store, row, now=lambda: NOW)
        second = processing.record_waiting_review(store, row, now=lambda: NOW)
        self.assertTrue(first["recorded"])
        self.assertEqual(second["reason"], "already recorded")
        self.assertEqual(len(store.events), 1)
        event = store.events[0]
        self.assertEqual(event["type"], "assignment.waiting_review")
        self.assertEqual(event["approval_ref"], "comment-88")
        self.assertEqual(event["revision"], 2)


class OnDelivery(unittest.TestCase):
    def test_worker_delivery_moves_to_review_and_logs_the_requirement(self):
        store = Store()
        row = assignment()
        index = {"assignments": {"a1": row}}
        result = processing.on_delivery(
            context(store), index, THREAD, 7, {"id": 91}, delivery(), {})
        self.assertEqual(result, ("delivery", ""))
        self.assertEqual(row["status"], "waiting_review")
        self.assertEqual(row["delivery_comment_id"], 91)
        self.assertEqual([event["type"] for event in store.events],
                         ["assignment.delivery"])
        self.assertEqual(store.events[0]["revision"], 2)

    def test_unmatched_worker_delivery_is_a_visible_person_item(self):
        store = Store()
        result = processing.on_delivery(
            context(store), {"assignments": {}}, THREAD, 7,
            {"id": 91}, delivery(), {})
        self.assertEqual(result[0], "needs_person")
        self.assertIn("unmatched delivery", result[1])
        self.assertEqual(store.events[0]["type"], "assignment.unmatched")

    def test_long_lived_role_uses_its_own_route_not_an_assignment(self):
        store = Store()
        called = []
        result = processing.on_delivery(context(
            store, route_assistant_delivery=lambda *args: called.append(args) or {
                "dispatched": True}), {"assignments": {}}, THREAD, 7,
            {"id": 91}, delivery(marker="SC"), {})
        self.assertEqual(result, ("delivery", ""))
        self.assertEqual(len(called), 1)
        self.assertEqual(store.events, [])

    def test_requirement_refusal_is_not_recorded_as_a_success(self):
        store = Store()
        row = assignment(status="waiting_requirement")
        result = processing.on_delivery(
            context(store), {"assignments": {"a1": row}}, THREAD, 7,
            {"id": 91}, delivery(), {})
        self.assertEqual(result[0], "needs_person")
        self.assertIn("not approved", result[1])
        self.assertEqual([event["type"] for event in store.events],
                         ["assignment.delivery_refused"])

    def test_at_uses_the_referenced_assignment(self):
        store = Store()
        row = assignment()
        referenced = []
        result = processing.on_delivery(context(
            store, at_mode=lambda issue: True,
            referenced_assignment=lambda *args: referenced.append(args) or (
                row, "requirement")), {"assignments": {"a1": row}}, THREAD, 7,
            {"id": 91}, delivery(), {})
        self.assertEqual(result, ("delivery", ""))
        self.assertEqual(referenced[0][4], "wk-demo-12345678")
        self.assertEqual(row["matched_by"], "requirement")


if __name__ == "__main__":
    unittest.main()
