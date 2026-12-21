"""Public-context tests for prepared-action flow and requirement gates."""
from __future__ import annotations

import unittest

from super_agent import flow, requirements
from super_agent.engine_parts import requirement_events as events

THREAD = "owner/demo#7"
REFERENCE = {"requirement_id": "req-demo", "revision": 3,
             "requirement_hash": "sha256:" + "ab" * 32}
PACKAGE = dict(REFERENCE, status="approved")


def index_with(assignment=None, package=PACKAGE):
    assignments = {"a1": assignment} if assignment is not None else {}
    return {"assignments": assignments,
            "requirements": {"requirements": {THREAD: {"current": package}}}}


def context(index=None, *, selected=flow.AT, flow_error=""):
    return events.PreparedContext(
        flow_selection=lambda issue: (selected, flow_error),
        load_index=lambda: index if index is not None else index_with(),
        thread_key=lambda issue: THREAD,
        requirement_current=lambda index, thread: requirements.current(
            index.get("requirements") or {}, thread))


def record(**changes):
    row = {"issue": 7, "assignment_id": "a1", "payload": dict(REFERENCE)}
    row.update(changes)
    return row


class PreparedGate(unittest.TestCase):
    def test_flow_error_precedes_the_index_read(self):
        ctx = events.PreparedContext(
            flow_selection=lambda issue: ("invalid", "two flow labels"),
            load_index=lambda: (_ for _ in ()).throw(
                AssertionError("index read after invalid flow")),
            thread_key=lambda issue: THREAD,
            requirement_current=lambda index, thread: None)
        self.assertEqual(events.prepared_error(ctx, record()),
                         "invalid Issue flow: two flow labels")

    def test_flow_hold_is_refused_even_in_standard_mode(self):
        assignment = {"status": "blocked", "flow_hold_reason": "flow.changed"}
        result = events.prepared_error(context(
            index_with(assignment), selected=flow.STANDARD), record())
        self.assertEqual(result,
                         "prepared action Assignment is paused by a flow change")

    def test_standard_action_needs_no_requirement_version(self):
        self.assertEqual(events.prepared_error(
            context(index_with(), selected=flow.STANDARD),
            record(payload={})), "")

    def test_at_action_requires_a_version_and_an_approved_current(self):
        self.assertEqual(events.prepared_error(context(), record(payload={})),
                         "AT-mode prepared action has no requirement version")
        result = events.prepared_error(
            context(index_with(package=None)), record())
        self.assertEqual(result,
                         "prepared action requirement is no longer approved")

    def test_superseded_requirement_is_refused(self):
        stale = dict(REFERENCE, revision=2)
        self.assertEqual(events.prepared_error(context(), record(payload=stale)),
                         "prepared action belongs to a superseded requirement")

    def test_waiting_and_mismatched_assignments_are_refused(self):
        waiting = dict(REFERENCE, status="waiting_requirement")
        self.assertEqual(events.prepared_error(
            context(index_with(waiting)), record()),
            "prepared action Assignment is waiting for a requirement")
        mismatch = dict(REFERENCE, status="working", revision=2)
        self.assertEqual(events.prepared_error(
            context(index_with(mismatch)), record()),
            "prepared action and Assignment versions differ")

    def test_nested_payload_with_matching_assignment_is_replayable(self):
        assignment = dict(REFERENCE, status="working")
        nested = {"thread": THREAD, "payload": dict(REFERENCE)}
        self.assertEqual(events.prepared_error(
            context(index_with(assignment)), record(payload=nested)), "")


if __name__ == "__main__":
    unittest.main()
