"""Public-context tests for closing needs_person rows without cross-repo leaks."""
from __future__ import annotations

import unittest

from super_agent import needs
from super_agent.engine_parts import closed_needs as closed

NOW = "2026-12-09T00:00:00+00:00"
THREAD = "owner/demo#7"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def context(store, *, state="closed", live=None, skipped=None, cfg=None):
    return closed.ClosedNeedsContext(
        store=store, cfg=cfg or {"github": {"repo": "owner/demo"}},
        skipped=skipped if skipped is not None else set(),
        live=live if live is not None else set(),
        issue_state=lambda issue: state, now=lambda: NOW)


def index_with(*, local=True, foreign=False):
    issues = {}
    if local:
        issues[THREAD] = {"needs_person": [{"comment_id": 91, "reason": "stuck"}]}
    if foreign:
        issues["owner/other#7"] = {"needs_person": [{"comment_id": 92}]}
    return {"issues": issues}


class ResolveClosed(unittest.TestCase):
    def test_foreign_thread_is_logged_once_and_never_resolved(self):
        store = Store()
        skipped = set()
        index = index_with(local=False, foreign=True)
        for _ in range(2):
            self.assertEqual(closed.resolve_closed(context(
                store, skipped=skipped), index), 0)
        self.assertEqual([row["type"] for row in store.events],
                         ["needs_person.resolution_skipped"])
        self.assertNotIn(needs.MARKS, index)

    def test_live_issue_is_not_probed_or_resolved(self):
        store = Store()
        ctx = context(store, live={7})
        ctx = closed.ClosedNeedsContext(
            store=store, cfg=ctx.cfg, skipped=ctx.skipped, live=ctx.live,
            issue_state=lambda issue: (_ for _ in ()).throw(
                AssertionError("live issue was probed")), now=ctx.now)
        self.assertEqual(closed.resolve_closed(ctx, index_with()), 0)
        self.assertEqual(store.events, [])

    def test_unknown_issue_does_not_clear_the_person_row(self):
        store = Store()
        index = index_with()
        self.assertEqual(closed.resolve_closed(
            context(store, state="unknown"), index), 0)
        self.assertNotIn(needs.MARKS, index)

    def test_closed_local_issue_marks_and_logs_the_row(self):
        store = Store()
        index = index_with()
        self.assertEqual(closed.resolve_closed(context(store), index), 1)
        mark = index[needs.MARKS][needs.entry_key(THREAD, 91)]
        self.assertEqual(mark["state"], needs.RESOLVED)
        self.assertEqual(store.events[0]["type"], "needs_person.closed_resolved")
        self.assertEqual(store.events[0]["at"], NOW)

    def test_bad_limit_falls_back_without_stopping_the_pass(self):
        store = Store()
        cfg = {"github": {"repo": "owner/demo"},
               "engine": {"max_closed_thread_checks": "bad"}}
        self.assertEqual(closed.resolve_closed(
            context(store, cfg=cfg), {"issues": {}}), 0)


if __name__ == "__main__":
    unittest.main()
