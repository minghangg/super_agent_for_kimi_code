"""Public-context tests for long-lived-role delivery frames."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import assistant_delivery as assistant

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
        "dispatch": lambda action: {"dispatched": True, "ok": True},
        "note_undeliverable": lambda *args, **kwargs: None,
        "now": lambda: NOW,
    }
    values.update(changes)
    return assistant.AssistantContext(**values)


def delivery():
    return {"marker": "SC", "name": "scout-demo-12345678"}


def frame(**changes):
    row = {"thread": THREAD, "comment_id": 91, "issue": 7,
           "text": "report", "marker": "SC", "name": "scout",
           "action_id": "base", "ok": False}
    row.update(changes)
    return row


class Route(unittest.TestCase):
    def test_marker_spellings_cover_old_and_five_part_roles(self):
        self.assertTrue(assistant.is_long_lived("sc"))
        self.assertTrue(assistant.is_long_lived("REVIEWER"))
        self.assertFalse(assistant.is_long_lived("WK"))
        self.assertFalse(assistant.is_long_lived("QA"))

    def test_success_records_the_frame_and_dispatches_the_real_action(self):
        store = Store()
        dispatched = []
        result = assistant.route(context(
            store, dispatch=lambda action: dispatched.append(action) or {
                "dispatched": True, "ok": True}), {}, THREAD, 7,
            {"id": 91}, delivery())
        self.assertTrue(result["ok"])
        self.assertEqual(dispatched[0]["event"], "event.agent.supervisor")
        self.assertEqual(dispatched[0]["payload"]["kind"], "assistant_delivery")
        records = store.events
        self.assertEqual([row["type"] for row in records], ["route.decided"])

    def test_existing_attempt_is_not_sent_twice(self):
        store = Store(attempted=1)
        index = {}
        result = assistant.route(context(
            store, dispatch=lambda action: (_ for _ in ()).throw(
                AssertionError("duplicate dispatch"))), index, THREAD, 7,
            {"id": 91}, delivery())
        self.assertEqual(result["reason"], "already attempted")
        self.assertEqual(len(index[assistant.TABLE]), 1)

    def test_failure_updates_the_record_and_notifies_a_person(self):
        store = Store()
        notices = []
        index = {}
        result = assistant.route(context(
            store, dispatch=lambda action: {"dispatched": False,
                                            "reason": "dispatch disabled"},
            note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs))), index, THREAD, 7, {"id": 91}, delivery())
        self.assertFalse(result["dispatched"])
        record = next(iter(index[assistant.TABLE].values()))
        self.assertFalse(record["ok"])
        self.assertIn("dispatch disabled", notices[0][0][3])
        self.assertIn("dispatch disabled", notices[0][1]["once_key"])


class Retry(unittest.TestCase):
    def test_candidates_skip_settled_refused_attempted_and_incomplete_records(self):
        index = {assistant.TABLE: {
            "ok": frame(ok=True), "refused": frame(refused=True),
            "no_text": frame(text=""), "valid": frame()}}
        store = Store()
        plans = assistant.candidates(index, attempted=store.action_attempted)
        self.assertEqual([plan["key"] for plan in plans], ["valid"])
        store.attempted = 1
        self.assertEqual(assistant.candidates(
            index, attempted=store.action_attempted), [])

    def test_retry_dispatches_and_settles_in_the_assistant_table(self):
        store = Store()
        index = {assistant.TABLE: {"key": frame()}}
        sent = assistant.retry(context(store), index)
        self.assertEqual(sent, 1)
        self.assertTrue(index[assistant.TABLE]["key"]["ok"])

    def test_failed_retry_reports_the_current_reason(self):
        store = Store()
        notices = []
        index = {assistant.TABLE: {"key": frame()}}
        sent = assistant.retry(context(
            store, dispatch=lambda action: {"dispatched": False,
                                            "reason": "not allowlisted"},
            note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs))), index)
        self.assertEqual(sent, 0)
        self.assertIn("not allowlisted", notices[0][0][3])


if __name__ == "__main__":
    unittest.main()
