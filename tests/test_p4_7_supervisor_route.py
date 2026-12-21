"""Public-context tests for legacy supervisor routing and retries."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import supervisor_route as routes

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self, attempted=0):
        self.attempted = attempted
        self.events = []

    def action_attempted(self, base):
        return self.attempted

    def log_event(self, row):
        self.events.append(row)


def route_context(store, **changes):
    values = {
        "store": store,
        "supervisor_sid": lambda index: "session_supervisor",
        "note_undeliverable": lambda *args, **kwargs: None,
        "route_action": lambda *args, **kwargs: {"args": args, "kwargs": kwargs},
        "dispatch": lambda action: {"dispatched": True, "ok": True},
        "clear_route_refusal": lambda record: None,
        "count_route_refusal": lambda *args: None,
        "now": lambda: NOW,
    }
    values.update(changes)
    return routes.SupervisorRouteContext(**values)


def retry_context(store, **changes):
    values = {
        "store": store,
        "undecidable": lambda thread, cid, key: None,
        "note_undeliverable": lambda *args, **kwargs: None,
        "issue_state": lambda issue: "open",
        "route_supervisor": lambda *args: {"dispatched": True},
        "now": lambda: NOW,
    }
    values.update(changes)
    return routes.SupervisorRetryContext(**values)


def record(**changes):
    row = {"thread": THREAD, "comment_id": 91, "issue": 7,
           "verdict": "pass", "sup_eligible": True, "action_id": "base",
           "ok": False}
    row.update(changes)
    return row


def retry_index(value):
    return {"supervisor_routes": {"key": value},
            "assignments": {"a": {"thread": THREAD, "issue": 7}}}


class RouteSupervisor(unittest.TestCase):
    def test_existing_attempt_is_not_dispatched_again(self):
        store = Store(attempted=1)
        index = {}
        result = routes.route_supervisor(route_context(
            store, supervisor_sid=lambda index: (_ for _ in ()).throw(
                AssertionError("identity read after an existing attempt"))),
            index, THREAD, 7, {"id": 91}, {"verdict": "pass"}, "key", "base")
        self.assertEqual(result["reason"], "already attempted")
        self.assertTrue(index["supervisor_routes"]["key"]["sup_eligible"])

    def test_missing_sid_marks_the_record_and_calls_the_person_sink(self):
        store = Store()
        notices = []
        index = {}
        result = routes.route_supervisor(route_context(
            store, supervisor_sid=lambda index: "",
            note_undeliverable=lambda *args, **kwargs: notices.append((args, kwargs))),
            index, THREAD, 7, {"id": 91}, {"verdict": "pass"}, "key", "base")
        saved = index["supervisor_routes"]["key"]
        self.assertEqual(result["reason"], "no supervisor sid")
        self.assertFalse(saved["ok"])
        self.assertTrue(saved["undeliverable"])
        self.assertEqual(notices[0][1]["once_key"], "sid:key")

    def test_success_updates_the_record_and_clears_refusal_state(self):
        store = Store()
        dispatched = []
        cleared = []
        result = routes.route_supervisor(route_context(
            store, dispatch=lambda action: dispatched.append(action) or {
                "dispatched": True, "ok": True, "action_id": "attempt"},
            clear_route_refusal=lambda record: cleared.append(record)),
            {}, THREAD, 7, {"id": 91}, {"verdict": "pass"}, "key", "base")
        self.assertTrue(result["ok"])
        self.assertEqual(dispatched[0]["kwargs"]["target_role"], "supervisor")
        self.assertEqual(dispatched[0]["args"][3]["sid"], "session_supervisor")
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["action_id"], "attempt")
        self.assertTrue(cleared[0]["ok"])
        self.assertEqual(store.events[0]["type"], "route.decided")

    def test_refusal_is_counted_and_logged(self):
        store = Store()
        counted = []
        result = routes.route_supervisor(route_context(
            store, dispatch=lambda action: {
                "dispatched": False, "refused": True, "reason": "denied"},
            count_route_refusal=lambda *args: counted.append(args)),
            {}, THREAD, 7, {"id": 91}, {"verdict": "pass"}, "key", "base")
        self.assertTrue(result["refused"])
        self.assertEqual(len(counted), 1)
        self.assertEqual(store.events[0]["reason"], "denied")


class RetrySupervisor(unittest.TestCase):
    def test_retry_uses_the_stored_verdict_and_route_key(self):
        store = Store()
        calls = []
        sent = routes.retry_supervisor_routes(retry_context(
            store, route_supervisor=lambda *args: calls.append(args) or {
                "dispatched": True}), retry_index(record()))
        self.assertEqual(sent, 1)
        args = calls[0]
        self.assertEqual(args[1:3], (THREAD, 7))
        self.assertEqual(args[3], {"id": 91, "body": "", "author": ""})
        self.assertEqual(args[4], {"verdict": "pass"})
        self.assertEqual(args[5:], ("key", "base"))

    def test_undecidable_record_is_reported_not_retried(self):
        store = Store()
        called = []
        value = record()
        del value["sup_eligible"]
        sent = routes.retry_supervisor_routes(retry_context(
            store, undecidable=lambda *args: called.append(args),
            route_supervisor=lambda *args: (_ for _ in ()).throw(
                AssertionError("undecidable route retried"))), retry_index(value))
        self.assertEqual(sent, 0)
        self.assertEqual(called, [(THREAD, 91, "key")])

    def test_missing_issue_coordinate_is_visible(self):
        store = Store()
        notices = []
        value = record()
        index = retry_index(value)
        index["assignments"] = {}
        sent = routes.retry_supervisor_routes(retry_context(
            store, note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs))), index)
        self.assertEqual(sent, 0)
        self.assertEqual(notices[0][1]["once_key"], "retry-issue:key")

    def test_closed_issue_marks_the_record_permanent(self):
        store = Store()
        value = record()
        sent = routes.retry_supervisor_routes(retry_context(
            store, issue_state=lambda issue: "closed"), retry_index(value))
        self.assertEqual(sent, 0)
        self.assertTrue(value["permanent"])
        self.assertEqual([row["type"] for row in store.events],
                         ["route.supervisor_skipped_closed"])


if __name__ == "__main__":
    unittest.main()
