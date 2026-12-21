"""Public-DTO tests for PM recipients and QA review target selection."""
from __future__ import annotations

import unittest

from super_agent import requirements
from super_agent.engine_parts import route_targets as targets

THREAD = "owner/demo#7"
NO_REFERENCE = "no active Assignment matches the requirement reference"


def pm_context(*, ledger=None, data=None, problem="", events=None):
    return targets.PmTargetContext(
        issue_session_entry=lambda thread: ledger or {},
        project_for_repo=lambda repo: "demo" if repo == "owner/demo" else None,
        project_for=lambda issue: None,
        session_map=lambda: (data or {}, problem),
        log_event=(events.append if events is not None else lambda row: None),
        now=lambda: "2026-12-09T00:00:00+00:00")


def review_context(*, at=False, referenced=None):
    return targets.ReviewTargetContext(
        at_mode=lambda issue: at,
        referenced_assignment=referenced or (
            lambda index, thread, issue, comment: (None, NO_REFERENCE)))


def worker(cid, *, status="waiting_review"):
    return {"thread": THREAD, "role": "worker", "status": status,
            "delivery_comment_id": cid}


def qa(key="qa-demo-12345678", *, reference=None):
    row = {"thread": THREAD, "role": "qa", "status": "waiting_review",
           "session_key": key}
    row.update(reference or {})
    return row


class PmTarget(unittest.TestCase):
    def test_explicit_binding_wins_without_reading_the_map(self):
        ctx = targets.PmTargetContext(
            issue_session_entry=lambda thread: {"pm": {"session": "session_bound"}},
            project_for_repo=lambda repo: "demo",
            project_for=lambda issue: None,
            session_map=lambda: (_ for _ in ()).throw(
                AssertionError("the fallback map must not be read")),
            log_event=lambda row: None, now=lambda: "now")
        self.assertEqual(targets.pm_target(ctx, THREAD, 7), {
            "project": "demo", "pm_sid": "session_bound", "target_role": "pm"})

    def test_repo_scope_selects_the_current_project_pm(self):
        ctx = pm_context(data={
            "pm-demo-12345678": {"id": "session_demo"},
            "pm-other-12345678": {"id": "session_other"}})
        self.assertEqual(targets.pm_target(ctx, THREAD, 7)["pm_sid"],
                         "session_demo")

    def test_unreadable_map_is_visible_and_returns_no_blank_success(self):
        events = []
        ctx = pm_context(problem="sessions.json 读不出", events=events)
        self.assertEqual(targets.pm_target(ctx, THREAD, 7), {
            "project": "demo", "pm_sid": "", "target_role": "pm"})
        self.assertEqual(events, [{
            "type": "session_map.unreadable", "at": "2026-12-09T00:00:00+00:00",
            "where": "_pm_target", "detail": "sessions.json 读不出"}])


class ReviewTarget(unittest.TestCase):
    def test_newest_worker_delivery_wins_including_close_reconcile(self):
        index = {"assignments": {
            "old": worker(10), "new": worker(12, status="close_reconcile"),
            "no_delivery": {"thread": THREAD, "role": "worker",
                            "status": "waiting_review"}}}
        selected, error = targets.review_target(
            review_context(), index, THREAD, 7, {})
        self.assertIs(selected, index["assignments"]["new"])
        self.assertEqual(error, "")

    def test_worker_from_another_thread_or_terminal_state_is_not_a_candidate(self):
        index = {"assignments": {
            "other": dict(worker(10), thread="owner/other#7"),
            "done": worker(11, status="completed")}}
        selected, error = targets.review_target(
            review_context(), index, THREAD, 7, {})
        self.assertIsNone(selected)
        self.assertEqual(error, "no active worker assignment")

    def test_at_referenced_assignment_wins(self):
        expected = worker(10)
        referenced = lambda index, thread, issue, comment: (expected, "")
        selected, error = targets.review_target(
            review_context(at=True, referenced=referenced),
            {"assignments": {}}, THREAD, 7, {})
        self.assertIs(selected, expected)
        self.assertEqual(error, "")

    def test_at_real_requirement_error_does_not_fall_through(self):
        referenced = lambda index, thread, issue, comment: (None, "revision mismatch")
        selected, error = targets.review_target(
            review_context(at=True, referenced=referenced),
            {"assignments": {"worker": worker(10)}}, THREAD, 7, {})
        self.assertIsNone(selected)
        self.assertEqual(error, "revision mismatch")

    def test_exact_qa_only_assignment_matches(self):
        expected = qa()
        index = {"assignments": {
            "qa": expected, "other": qa("qa-demo-87654321")}}
        selected, error = targets.review_target(
            review_context(), index, THREAD, 7,
            {"session_key": "qa-demo-12345678"})
        self.assertIs(selected, expected)
        self.assertEqual(error, "")

    def test_multiple_qa_matches_are_refused(self):
        index = {"assignments": {"one": qa(), "two": qa()}}
        selected, error = targets.review_target(
            review_context(), index, THREAD, 7,
            {"session_key": "qa-demo-12345678"})
        self.assertIsNone(selected)
        self.assertEqual(error, "multiple QA Assignments match the review")

    def test_at_qa_fallback_requires_the_same_requirement_reference(self):
        package = {"requirement_id": "req-demo", "revision": 3,
                   "requirement_hash": "sha256:" + "ab" * 32}
        body = requirements.reference_marker(package)
        matching = qa(reference=package)
        stale = qa(reference=dict(package, revision=2))
        index = {"assignments": {"stale": stale}}
        selected, error = targets.review_target(
            review_context(at=True), index, THREAD, 7,
            {"session_key": "qa-demo-12345678", "body": body})
        self.assertIsNone(selected)
        self.assertEqual(error, NO_REFERENCE)
        index["assignments"]["matching"] = matching
        selected, error = targets.review_target(
            review_context(at=True), index, THREAD, 7,
            {"session_key": "qa-demo-12345678", "body": body})
        self.assertEqual(error, "")
        self.assertIs(selected, matching)


if __name__ == "__main__":
    unittest.main()
