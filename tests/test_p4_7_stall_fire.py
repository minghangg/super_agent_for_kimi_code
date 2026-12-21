"""Public-context tests for the shared PM/AT stall notice."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import watchdog

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def context(store, **changes):
    values = {
        "store": store,
        "route_pm_frame": lambda *args, **kwargs: {"dispatched": True, "ok": True},
        "route_at_frame": lambda *args, **kwargs: {"dispatched": True, "ok": True},
        "note_undeliverable": lambda *args, **kwargs: None,
        "pm_needs_person": lambda *args: None,
        "now": lambda: NOW,
    }
    values.update(changes)
    return watchdog.StallContext(**values)


def fire(ctx, kind, *, entry=None):
    return watchdog.fire_stall(
        ctx, {}, THREAD, issue=7, comment_id=91, seq=2, table=f"{kind}_stall",
        entry=entry or {"rounds": 3}, kind=kind, assignment="a1",
        body_text="stalled", row_reason=f"{kind}.stall[user]",
        row_detail="detail")


class FireStall(unittest.TestCase):
    def test_pm_notice_uses_the_pm_route_and_remembers_the_hold(self):
        store = Store()
        calls = []
        entry = {"rounds": 3}
        result = fire(context(store, route_pm_frame=lambda *args, **kwargs:
                              calls.append((args, kwargs)) or {
                                  "dispatched": True, "ok": True}), "pm", entry=entry)
        self.assertTrue(result["fired"])
        self.assertEqual(result["hold_seq"], 2)
        self.assertEqual(calls[0][1]["action_key"], f"pm_stall:{THREAD}:2")
        self.assertIn("3 rounds", calls[0][1]["reason"])
        self.assertEqual(store.events[0]["type"], "pm.stall")

    def test_at_notice_uses_the_at_route_and_comment_zero(self):
        store = Store()
        calls = []
        fire(context(store, route_at_frame=lambda *args, **kwargs:
                     calls.append((args, kwargs)) or {
                         "dispatched": True, "ok": True}), "at")
        self.assertEqual(calls[0][0][3], {"id": 0})
        self.assertEqual(calls[0][1]["kind"], "at_stall")
        self.assertEqual(store.events[0]["type"], "at.stall")

    def test_failed_notice_writes_the_person_rows_and_outcome(self):
        store = Store()
        notices = []
        people = []
        result = fire(context(
            store, route_pm_frame=lambda *args, **kwargs: {
                "dispatched": False, "reason": "denied"},
            note_undeliverable=lambda *args, **kwargs: notices.append(
                (args, kwargs)),
            pm_needs_person=lambda *args: people.append(args)), "pm")
        self.assertEqual(result["result"], "denied")
        self.assertEqual(notices[0][1]["once_key"], f"pmstall:{THREAD}:2")
        self.assertEqual(people[0][1:3], (THREAD, 91))
        self.assertFalse(store.events[0]["dispatched"])


if __name__ == "__main__":
    unittest.main()
