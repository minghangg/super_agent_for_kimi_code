"""Public-input tests for project flow selection and allowlist synchronization."""
from __future__ import annotations

import unittest

from super_agent import flow
from super_agent.engine_parts import project_runtime as runtime

NOW = "2026-12-09T00:00:00+00:00"


class Source:
    def __init__(self, selected=None, error=None):
        self.selected = selected
        self.error = error

    def flow(self, issue):
        if self.error:
            raise self.error
        return self.selected


class Projects:
    def __init__(self, *, at=False, result=None):
        self.at = at
        self.result = result or {}

    def project(self, name):
        return {"at_mode": self.at}

    def sync_issues(self, project, numbers):
        return self.result


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def sync(store, projects, project="demo", numbers=(3, 1)):
    summary = {}
    result = runtime.sync_issues(runtime.SyncContext(store=store, now=lambda: NOW),
                                 projects, project, numbers, summary)
    return result, summary


class FlowSelection(unittest.TestCase):
    def test_explicit_source_flow_wins(self):
        self.assertEqual(runtime.flow_selection(
            Source(flow.AT), Projects(), 7, "demo"), (flow.AT, ""))
        self.assertEqual(runtime.flow_selection(
            Source(flow.STANDARD), Projects(at=True), 7, "demo"),
            (flow.STANDARD, ""))

    def test_missing_flow_uses_the_project_default(self):
        self.assertEqual(runtime.flow_selection(
            Source(), Projects(at=True), 7, "demo"), (flow.AT, ""))
        self.assertEqual(runtime.flow_selection(
            Source(), Projects(at=False), 7, "demo"), (flow.STANDARD, ""))

    def test_flow_error_is_returned_not_raised(self):
        result = runtime.flow_selection(
            Source(error=flow.FlowError("conflict")), Projects(), 7, "demo")
        self.assertEqual(result, ("invalid", "conflict"))


class SyncIssues(unittest.TestCase):
    def test_unowned_repository_is_skipped(self):
        result, summary = sync(Store(), None, project=None)
        self.assertIn("skipped", result)
        self.assertEqual(summary, {})

    def test_changed_sync_logs_sorted_issue_numbers(self):
        store = Store()
        result, summary = sync(store, Projects(result={"changed": True}))
        self.assertTrue(result["changed"])
        self.assertEqual(store.events[0]["issues"], [1, 3])
        self.assertEqual(summary, {})

    def test_failed_sync_is_visible_in_summary_and_event(self):
        store = Store()
        result, summary = sync(store, Projects(result={"error": "read-only"}))
        self.assertEqual(result["error"], "read-only")
        self.assertEqual(summary["warnings"], ["allowlist.sync: read-only"])
        self.assertEqual(store.events[0]["type"], "allowlist.sync_failed")

    def test_unchanged_sync_is_quiet(self):
        store = Store()
        _result, summary = sync(store, Projects(result={"changed": False}))
        self.assertEqual(store.events, [])
        self.assertEqual(summary, {})


if __name__ == "__main__":
    unittest.main()
