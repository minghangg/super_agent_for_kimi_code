"""Public-context tests for AT requirement event and Assignment matching."""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent import requirements
from super_agent.engine_parts import requirement_events as events

THREAD = "owner/demo#7"
PACKAGE = {"requirement_id": "req-demo", "revision": 3,
           "requirement_hash": "sha256:" + "ab" * 32, "status": "approved"}
COMMENT = {"body": requirements.reference_marker(PACKAGE)}


def context(*, at=True):
    return events.RequirementContext(
        at_verified=lambda thread, comment: True,
        supervisor_verified=lambda comment: True,
        at_mode=lambda issue: at)


def index_with(package=PACKAGE, assignments=None):
    return {"requirements": {"requirements": {THREAD: {"current": package}}},
            "assignments": assignments or {}}


def worker(cid, *, name="wk-demo-12345678", status="working"):
    return {"thread": THREAD, "role": "worker", "session_key": name,
            "delivery_comment_id": cid, **PACKAGE, "status": status}


class Projection(unittest.TestCase):
    def test_projection_repairs_only_a_missing_or_malformed_block(self):
        index = {}
        value = events.projection(index)
        self.assertEqual(value["schema_version"], requirements.SCHEMA_VERSION)
        self.assertIs(events.projection(index), value)

    def test_apply_passes_verifiers_history_and_scope(self):
        seen = {}
        current = dict(PACKAGE)
        projection = {"requirements": {THREAD: {"current": current}}}

        def project_comments(comments, original, **kwargs):
            seen.update(kwargs)
            return projection

        with mock.patch.object(requirements, "project_comments",
                               side_effect=project_comments):
            result = events.apply(context(), {}, THREAD, [{"id": 1}], False)
        self.assertEqual(result, current)
        self.assertFalse(seen["history_read_complete"])
        self.assertEqual(seen["history_scope"], THREAD)
        self.assertTrue(seen["package_verifier"]({"id": 1}))
        self.assertTrue(seen["approval_verifier"]({"id": 2}))


class EventError(unittest.TestCase):
    def test_standard_flow_needs_no_requirement_marker(self):
        self.assertEqual(events.event_error(
            context(at=False), {}, THREAD, 7, {}), "")

    def test_missing_marker_and_unapproved_current_are_distinct(self):
        self.assertEqual(events.event_error(
            context(), {}, THREAD, 7, {}),
            "missing or ambiguous requirement revision marker")
        self.assertEqual(events.event_error(
            context(), index_with(None), THREAD, 7, COMMENT),
            "current requirement revision is not approved")

    def test_stale_event_and_assignment_mismatch_are_refused(self):
        stale = dict(PACKAGE, revision=2)
        self.assertEqual(events.event_error(
            context(), index_with(), THREAD, 7,
            {"body": requirements.reference_marker(stale)}),
            "event belongs to a stale requirement revision")
        self.assertEqual(events.event_error(
            context(), index_with(), THREAD, 7, COMMENT, stale),
            "event and Assignment requirement revisions differ")

    def test_exact_approved_reference_passes(self):
        self.assertEqual(events.event_error(
            context(), index_with(), THREAD, 7, COMMENT, PACKAGE), "")


class ReferencedAssignment(unittest.TestCase):
    def test_newest_delivery_wins_when_no_worker_name_is_given(self):
        old = worker(10)
        new = worker(12)
        selected, error = events.referenced_assignment(
            context(), index_with(assignments={"old": old, "new": new}),
            THREAD, 7, COMMENT)
        self.assertIs(selected, new)
        self.assertEqual(error, "")

    def test_name_and_live_worker_filters_are_exact(self):
        matching = worker(10)
        other = worker(12, name="wk-demo-87654321")
        terminal = worker(13, status="completed")
        index = index_with(assignments={
            "matching": matching, "other": other, "terminal": terminal})
        selected, error = events.referenced_assignment(
            context(), index, THREAD, 7, COMMENT, matching["session_key"])
        self.assertIs(selected, matching)
        self.assertEqual(error, "")
        selected, error = events.referenced_assignment(
            context(), index_with(assignments={"terminal": terminal}),
            THREAD, 7, COMMENT)
        self.assertIsNone(selected)
        self.assertEqual(error, events.NO_MATCH)

    def test_requirement_error_short_circuits_candidate_selection(self):
        selected, error = events.referenced_assignment(
            context(), index_with(), THREAD, 7, {"body": "no marker"})
        self.assertIsNone(selected)
        self.assertEqual(error, "missing or ambiguous requirement revision marker")


if __name__ == "__main__":
    unittest.main()
