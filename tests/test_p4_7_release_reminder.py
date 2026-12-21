"""Public-context tests for release-timeout reminder decisions."""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent.engine_parts import release_reminder as reminder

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
        "issue_state": lambda issue: "open",
        "supervisor_sid": lambda index: "session_supervisor",
        "note_skipped": lambda *args: None,
        "note_undeliverable": lambda *args, **kwargs: None,
        "dispatch": lambda action: {"dispatched": True, "ok": True},
        "now": lambda: NOW,
    }
    values.update(changes)
    return reminder.ReminderContext(**values)


def record():
    return {"thread": THREAD, "issue": 7, "delivery_comment_id": 91,
            "status": "close_reconcile"}


class Scan(unittest.TestCase):
    def run_scan(self, ctx, *, due=True, seconds=2000, problem=""):
        with mock.patch.object(reminder.watchdog_mod, "held_candidates",
                               return_value=[("a1", record())]), \
                mock.patch.object(reminder.watchdog_mod, "release_start",
                                  return_value="start"), \
                mock.patch.object(reminder.watchdog_mod, "overdue",
                                  return_value=(due, seconds, problem)):
            return reminder.scan(ctx, {}, timeout=1800)

    def test_timeout_config_uses_default_and_survives_bad_values(self):
        self.assertEqual(reminder.timeout_s({}), 1800.0)
        self.assertEqual(reminder.timeout_s({"release_timeout_s": "20"}), 20.0)
        self.assertEqual(reminder.timeout_s({"release_timeout_s": "bad"}), 1800.0)

    def test_missing_start_and_not_due_do_not_dispatch(self):
        skipped = []
        store = Store()
        sent = self.run_scan(context(
            store, note_skipped=lambda *args: skipped.append(args)), problem="no start")
        self.assertEqual(sent, 0)
        self.assertEqual(len(skipped), 1)
        self.assertEqual(self.run_scan(context(store), due=False), 0)

    def test_existing_attempt_is_not_repeated(self):
        store = Store(attempted=1)
        self.assertEqual(self.run_scan(context(store)), 0)
        self.assertEqual(store.events, [])

    def test_missing_sid_is_a_person_item(self):
        store = Store()
        notices = []
        sent = self.run_scan(context(
            store, supervisor_sid=lambda index: "",
            note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs))))
        self.assertEqual(sent, 0)
        self.assertEqual(notices[0][1]["once_key"], "nosid:a1:start")

    def test_overdue_success_dispatches_and_logs(self):
        store = Store()
        actions = []
        sent = self.run_scan(context(
            store, dispatch=lambda action: actions.append(action) or {
                "dispatched": True, "ok": True}))
        self.assertEqual(sent, 1)
        self.assertEqual(actions[0]["payload"]["started_at"], "start")
        self.assertEqual(actions[0]["payload"]["kind"], "release_timeout")
        self.assertEqual([row["type"] for row in store.events],
                         ["release_timeout.reminded"])

    def test_refused_dispatch_is_visible_and_not_counted(self):
        store = Store()
        notices = []
        sent = self.run_scan(context(
            store, dispatch=lambda action: {"dispatched": False,
                                            "reason": "denied"},
            note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs))))
        self.assertEqual(sent, 0)
        self.assertEqual(notices[0][1]["once_key"], "timeout:a1:start")
        self.assertIn("denied", notices[0][0][3])


if __name__ == "__main__":
    unittest.main()
