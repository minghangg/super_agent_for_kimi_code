"""Public-context tests for manually resuming a paused Issue read."""
from __future__ import annotations

import unittest

from super_agent import needs
from super_agent.engine_parts import pause

NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self, index):
        self.index = index
        self.events = []
        self.saved = 0

    def load_index(self):
        return self.index

    def save_index(self, index):
        self.saved += 1
        self.index = index

    def log_event(self, row):
        self.events.append(row)


def context(store):
    return pause.ResumeContext(store=store, now=lambda: NOW)


def paused_index():
    row = {"state": "needs_person", "read_paused": {
        "reason": pause.READ_PAGINATION_INCOMPLETE},
        "needs_person": [{"comment_id": 0,
                          "reason": pause.READ_PAGINATION_INCOMPLETE}]}
    return {"issues": {"owner/repo#7": row,
                       "demo#7": {"state": "needs_person",
                                  "read_paused": {"reason": "history"},
                                  "needs_person": []}}}


class Resume(unittest.TestCase):
    def test_invalid_issue_does_not_read_the_store(self):
        store = Store({})
        store.load_index = lambda: (_ for _ in ()).throw(
            AssertionError("store read for an invalid issue"))
        result = pause.resume(context(store), "bad")
        self.assertFalse(result["changed"])
        self.assertIsNone(result["number"])
        self.assertIn("cannot read", result["reason"])

    def test_unknown_issue_is_not_saved(self):
        store = Store({"issues": {}})
        result = pause.resume(context(store), 7)
        self.assertEqual(result["reason"], "issue #7 is not in the index")
        self.assertEqual(store.saved, 0)

    def test_issue_without_a_pause_is_not_saved(self):
        store = Store({"issues": {"owner/repo#7": {"read_paused": {}}}})
        result = pause.resume(context(store), 7)
        self.assertEqual(result["reason"], "#7 has no read pause")
        self.assertEqual(store.saved, 0)

    def test_all_spellings_are_lifted_logged_marked_and_saved_once(self):
        index = paused_index()
        store = Store(index)
        result = pause.resume(context(store), 7, by="operator",
                              max_pages=20, detail="verified")
        self.assertTrue(result["changed"])
        self.assertEqual(result["number"], 7)
        self.assertEqual(store.saved, 1)
        self.assertEqual(len(store.events), 2)
        self.assertTrue(all(row["type"] == "read.resumed" for row in store.events))
        for key in ("owner/repo#7", "demo#7"):
            self.assertEqual(index["issues"][key]["read_paused"], {})
            self.assertEqual(index["issues"][key]["state"], "idle")
            self.assertEqual(index["issues"][key]["read_budget"]["max_pages"], 20)
        mark = index[needs.MARKS][needs.entry_key("owner/repo#7", 0)]
        self.assertEqual(mark["state"], needs.RESOLVED)
        self.assertEqual(mark["by"], "operator")


if __name__ == "__main__":
    unittest.main()
