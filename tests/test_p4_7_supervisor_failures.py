"""Public-context tests for supervisor delivery failure records."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import supervisor_failures as failures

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


def context(store, **changes):
    values = {
        "store": store,
        "noticed": set(),
        "supervisor_sid": lambda index: "session_supervisor",
        "note_undeliverable": lambda *args, **kwargs: None,
        "route_action": lambda *args, **kwargs: {"args": args, "kwargs": kwargs},
        "dispatch": lambda action: {"dispatched": True, "ok": True},
        "now": lambda: NOW,
    }
    values.update(changes)
    return failures.SupervisorFailureContext(**values)


class NoteUndeliverable(unittest.TestCase):
    def test_same_failure_writes_one_event_and_one_person_row(self):
        store = Store()
        ctx = context(store)
        index = {}
        for _ in range(2):
            failures.note_undeliverable(
                ctx, index, THREAD, 91, "no sid", issue=7)
        self.assertEqual(len(store.events), 1)
        self.assertEqual(store.events[0]["type"],
                         "route.supervisor_undeliverable")
        rows = index["issues"][THREAD]["needs_person"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"],
                         "route.supervisor_undeliverable[user]")

    def test_distinct_details_are_not_folded_together(self):
        store = Store()
        ctx = context(store)
        index = {}
        failures.note_undeliverable(ctx, index, THREAD, 91, "no sid", issue=7)
        failures.note_undeliverable(ctx, index, THREAD, 91, "refused", issue=7)
        self.assertEqual(len(store.events), 2)
        self.assertEqual(len(index["issues"][THREAD]["needs_person"]), 2)

    def test_explicit_notice_key_dedupes_only_the_machine_event(self):
        store = Store()
        ctx = context(store)
        index = {}
        failures.note_undeliverable(
            ctx, index, THREAD, 91, "first", once_key="same")
        failures.note_undeliverable(
            ctx, index, THREAD, 91, "second", once_key="same")
        self.assertEqual(len(store.events), 1)
        self.assertEqual(len(index["issues"][THREAD]["needs_person"]), 2)


class NoteSkipped(unittest.TestCase):
    def test_release_skip_is_logged_once_and_delegates_the_person_notice(self):
        store = Store()
        notices = []
        ctx = context(store, note_undeliverable=lambda *args, **kwargs:
                      notices.append((args, kwargs)))
        for _ in range(2):
            failures.note_skipped(ctx, {}, "a1", THREAD, 91, "no start")
        self.assertEqual([row["type"] for row in store.events],
                         ["release_timeout.skipped"])
        self.assertEqual(len(notices), 2)
        self.assertEqual(notices[0][1]["once_key"], "notime:a1")


class PmDeliveryFailure(unittest.TestCase):
    def test_missing_supervisor_sid_does_not_dispatch(self):
        store = Store()
        result = failures.pm_delivery_failure(context(
            store, supervisor_sid=lambda index: "",
            dispatch=lambda action: (_ for _ in ()).throw(
                AssertionError("dispatched without a supervisor"))),
            {}, THREAD, 7, 91, {"project": "demo"})
        self.assertEqual(result, {"dispatched": False,
                                  "reason": "no supervisor sid"})

    def test_existing_attempt_is_not_repeated(self):
        result = failures.pm_delivery_failure(
            context(Store(attempted=1)), {}, THREAD, 7, 91, {"project": "demo"})
        self.assertEqual(result["reason"], "already attempted")
        self.assertIn("action_id", result)

    def test_real_route_carries_project_issue_and_comment(self):
        dispatched = []
        result = failures.pm_delivery_failure(context(
            Store(), dispatch=lambda action: dispatched.append(action) or {
                "dispatched": True, "ok": True}),
            {}, THREAD, 7, 91, {"project": "demo"})
        self.assertTrue(result["ok"])
        action = dispatched[0]
        self.assertEqual(action["kwargs"]["target_role"], "supervisor")
        payload = action["args"][3]
        self.assertEqual((payload["project"], payload["issue"],
                          payload["review_comment_id"]), ("demo", 7, 91))
        self.assertEqual(payload["kind"], "pm_delivery_failed")


if __name__ == "__main__":
    unittest.main()
