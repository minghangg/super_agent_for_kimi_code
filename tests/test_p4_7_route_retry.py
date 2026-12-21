"""Public-context tests for stored review-route retries."""
from __future__ import annotations

import unittest

from super_agent import needs
from super_agent.engine_parts import route_retry as retry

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


def route(**changes):
    row = {"action_id": "route-base", "comment_id": 91, "thread": THREAD,
           "verdict": "pass", "qa_round": 2}
    row.update(changes)
    return row


def index_with(value):
    return {"routes": {"route-key": value},
            "assignments": {"a": {"thread": THREAD, "issue": 7}},
            "issues": {THREAD: {"needs_person": []}}}


def context(store, **changes):
    values = {
        "store": store,
        "issue_state": lambda issue: "open",
        "route_review": lambda *args, **kwargs: {"dispatched": True},
        "permanent_refusal": lambda reason: False,
        "append_needs_person": lambda index, thread, row: None,
        "supersede": lambda index, thread, cid, base: None,
        "now": lambda: NOW,
    }
    values.update(changes)
    return retry.RouteRetryContext(**values)


class RetryRoutes(unittest.TestCase):
    def test_success_reuses_the_verdict_round_and_supersedes_old_rows(self):
        store = Store()
        calls = []
        superseded = []

        def route_review(*args, **kwargs):
            calls.append((args, kwargs))
            return {"dispatched": True}

        sent = retry.retry_routes(context(
            store, route_review=route_review,
            supersede=lambda *args: superseded.append(args)), index_with(route()))
        self.assertEqual(sent, 1)
        args, kwargs = calls[0]
        self.assertEqual(args[1:3], (THREAD, 7))
        self.assertEqual(args[3], {"id": 91, "body": "", "author": ""})
        self.assertEqual(args[4], {"verdict": "pass"})
        self.assertEqual(kwargs, {"log_unverified": False, "qa_round": 2})
        self.assertEqual(superseded[0][1:], (THREAD, 91, "route-base"))

    def test_attempted_malformed_and_terminal_records_are_not_resent(self):
        store = Store(attempted=1)
        index = index_with(route())
        index["routes"]["bad"] = "not a dict"
        index["routes"]["done"] = route(ok=True)

        def forbidden(*args, **kwargs):
            raise AssertionError("a settled route must not be sent")

        self.assertEqual(retry.retry_routes(context(
            store, route_review=forbidden), index), 0)

    def test_closed_issue_marks_the_route_permanent_without_dispatch(self):
        store = Store()
        value = route()
        sent = retry.retry_routes(context(
            store, issue_state=lambda issue: "closed",
            route_review=lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("closed route dispatched"))), index_with(value))
        self.assertEqual(sent, 0)
        self.assertTrue(value["permanent"])
        self.assertEqual(value["permanent_reason"], "issue closed")
        self.assertEqual([row["type"] for row in store.events],
                         ["route.skipped_closed_issue"])

    def test_permanent_refusal_records_the_reason_and_person_row_once(self):
        store = Store()
        value = route()
        person = []
        sent = retry.retry_routes(context(
            store, route_review=lambda *args, **kwargs: {
                "dispatched": False, "reason": "creation mode forbids session"},
            permanent_refusal=lambda reason: True,
            append_needs_person=lambda index, thread, row: person.append(row)),
            index_with(value))
        self.assertEqual(sent, 0)
        self.assertEqual(value["permanent_reason"], "creation mode forbids session")
        self.assertEqual([row["type"] for row in store.events],
                         ["route.refused_permanent"])
        self.assertEqual(person[0]["reason"],
                         "route.refused_permanent: creation mode forbids session")

    def test_transient_refusal_remains_retryable(self):
        store = Store()
        value = route()
        sent = retry.retry_routes(context(
            store, route_review=lambda *args, **kwargs: {
                "dispatched": False, "reason": "temporary"}), index_with(value))
        self.assertEqual(sent, 0)
        self.assertNotIn("permanent", value)
        self.assertEqual(store.events, [])


class SupersedeRoute(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.index = index_with(route())
        self.rows = self.index["issues"][THREAD]["needs_person"]
        self.rows.extend([
            {"comment_id": 91, "reason": "route.undeliverable"},
            {"comment_id": 91, "reason": "other"},
            {"comment_id": 92, "reason": "route.undeliverable"}])

    def test_only_this_routes_rows_are_counted_and_logged(self):
        retry.supersede_route(self.store, self.index, THREAD, 91, "base", now=lambda: NOW)
        mark = self.index[needs.MARKS][needs.entry_key(THREAD, 91)]
        self.assertEqual(mark["state"], needs.SUPERSEDED)
        self.assertEqual(mark["entries"], 1)
        self.assertEqual(mark["superseded_by"], "base")
        self.assertEqual([row["type"] for row in self.store.events],
                         ["needs_person.superseded"])
        self.assertEqual(self.store.events[0]["entries"], 1)

    def test_existing_mark_and_empty_match_do_not_log_again(self):
        retry.supersede_route(self.store, self.index, THREAD, 91, "base", now=lambda: NOW)
        retry.supersede_route(self.store, self.index, THREAD, 91, "base", now=lambda: NOW)
        retry.supersede_route(self.store, self.index, THREAD, 93, "base", now=lambda: NOW)
        self.assertEqual(len(self.store.events), 1)


if __name__ == "__main__":
    unittest.main()
