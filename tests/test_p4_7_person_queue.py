"""Public-function tests for person rows, PM updates and alert cooldowns."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import person_queue as queue

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


def context(*, append=None, dispatch=None, now=100.0):
    append = append or (lambda index, thread, row: queue.append(
        index, thread, row, now=lambda: NOW))
    return queue.PersonQueueContext(
        store=object(), clock=lambda: now, cooldown_s=30.0,
        dispatch=dispatch or (lambda action: {"dispatched": True}),
        now=lambda: NOW, append=append)


class Append(unittest.TestCase):
    def test_duplicate_cid_and_reason_update_instead_of_piling_up(self):
        index = {}
        row = {"comment_id": 91, "reason": "stuck", "at": "old"}
        self.assertTrue(queue.append(index, THREAD, row, now=lambda: NOW))
        self.assertFalse(queue.append(
            index, THREAD, {"comment_id": 91, "reason": "stuck",
                            "detail": "new detail"}, now=lambda: NOW))
        rows = index["issues"][THREAD]["needs_person"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["at"], NOW)
        self.assertEqual(rows[0]["detail"], "new detail")

    def test_rows_without_a_cid_are_not_folded(self):
        index = {}
        row = {"reason": "global"}
        queue.append(index, THREAD, row, now=lambda: NOW)
        queue.append(index, THREAD, row, now=lambda: NOW)
        self.assertEqual(len(index["issues"][THREAD]["needs_person"]), 2)


class Rows(unittest.TestCase):
    def test_row_exists_requires_a_usable_matching_cid(self):
        index = {"issues": {THREAD: {"needs_person": [{"comment_id": 91}]}}}
        self.assertTrue(queue.row_exists(index, THREAD, "91"))
        self.assertFalse(queue.row_exists(index, THREAD, 92))
        self.assertFalse(queue.row_exists(index, THREAD, "bad"))

    def test_pm_row_updates_by_reason_not_by_comment_id(self):
        index = {}
        queue.pm_row(index, THREAD, 91, "pm.stall", "old", now=lambda: NOW)
        queue.pm_row(index, THREAD, 92, "pm.stall", "new", now=lambda: "new-at")
        rows = index["issues"][THREAD]["needs_person"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["comment_id"], 92)
        self.assertEqual(rows[0]["detail"], "new")
        self.assertEqual(rows[0]["at"], "new-at")


class Cooldown(unittest.TestCase):
    def test_missing_and_malformed_timestamps_allow_the_alert(self):
        self.assertTrue(queue.cooldown_ok({}, "needs_person", 100.0, 30.0))
        self.assertTrue(queue.cooldown_ok(
            {"cooldowns": {"needs_person": "bad"}}, "needs_person", 100.0, 30.0))

    def test_mark_and_threshold_are_exact(self):
        state = {}
        queue.mark_cooldown(state, "needs_person", 90.0)
        self.assertFalse(queue.cooldown_ok(state, "needs_person", 119.0, 30.0))
        self.assertTrue(queue.cooldown_ok(state, "needs_person", 120.0, 30.0))


class File(unittest.TestCase):
    def test_existing_row_stops_before_summary_or_dispatch(self):
        summary = {"needs_person": 0}
        index = {"issues": {THREAD: {"needs_person": [{"comment_id": 91}]}}}
        result = queue.file(context(), index, THREAD, 7, 91, "stuck", {}, summary)
        self.assertTrue(result)
        self.assertEqual(summary["needs_person"], 0)

    def test_new_row_dispatches_once_and_marks_the_cooldown(self):
        actions = []
        summary = {"needs_person": 0}
        rec = {}
        result = queue.file(context(dispatch=actions.append), {}, THREAD, 7, 91,
                            "stuck", rec, summary)
        self.assertFalse(result)
        self.assertEqual(summary["needs_person"], 1)
        self.assertEqual(rec["cooldowns"]["needs_person"], 100.0)
        self.assertEqual(actions[0]["event"], "event.agent.needs_person")
        self.assertEqual(actions[0]["payload"]["comment_id"], 91)

    def test_inside_cooldown_files_without_another_notification(self):
        actions = []
        summary = {"needs_person": 0}
        rec = {"cooldowns": {"needs_person": 95.0}}
        result = queue.file(context(dispatch=actions.append), {}, THREAD, 7, 91,
                            "stuck", rec, summary)
        self.assertFalse(result)
        self.assertEqual(summary["needs_person"], 1)
        self.assertEqual(actions, [])


if __name__ == "__main__":
    unittest.main()
