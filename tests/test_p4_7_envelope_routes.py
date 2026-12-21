"""Public-context tests for envelope construction and production logging."""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent import envelope
from super_agent.engine_parts import envelope_routes as routes

THREAD = "owner/demo#7"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def context(store, **changes):
    values = {"store": store,
              "verified_role": lambda thread, comment: "worker",
              "project_for": lambda issue: "demo"}
    values.update(changes)
    return routes.EnvelopeContext(**values)


class Build(unittest.TestCase):
    def test_legacy_thread_uses_project_and_verified_role(self):
        store = Store()
        seen = []
        with mock.patch.object(envelope, "legacy_map",
                               return_value={"type": "delivery"}) as mapped:
            result = routes.build(context(
                store, verified_role=lambda thread, comment: seen.append(comment) or "worker"),
                "42", {"id": 91, "body": "done"}, "delivery")
        self.assertEqual(result["project"], "demo")
        self.assertEqual(mapped.call_args.kwargs["from_role"], "worker")
        self.assertEqual(len(seen), 1)

    def test_triage_state_overrides_a_note(self):
        with mock.patch.object(envelope, "legacy_map",
                               return_value={"type": "note"}):
            result = routes.build(context(Store()), THREAD,
                                  {"id": 91, "body": "text"}, "review")
        self.assertEqual(result["type"], "review")



class Record(unittest.TestCase):
    def test_built_event_contains_no_body_or_claimed_key(self):
        store = Store()
        env = {"type": "delivery", "created_at": "now", "message_id": "m1",
               "thread": THREAD, "thread_scope": "issue", "from_role": "worker",
               "assignment_id": "a1", "payload_ref": {"cid": 91},
               "receipt_required": False, "steer_required": False}
        with mock.patch.object(routes, "build", return_value=env), \
                mock.patch.object(envelope, "validate", return_value=(True, "")):
            result = routes.record(context(store), THREAD, {"id": 91}, "delivery")
        self.assertIs(result, env)
        self.assertEqual(store.events[0]["type"], "envelope.built")
        self.assertNotIn("body", store.events[0])
        self.assertNotIn("claimed_name", store.events[0])

    def test_not_needed_and_unknown_have_distinct_events(self):
        store = Store()
        with mock.patch.object(routes, "build", return_value={
                "type": "", "declared_kind": "not_needed",
                "declared_action": "接单", "declared_role": "pm"}):
            routes.record(context(store), THREAD, {"id": 91}, "ignored")
        unknown = {"type": "", "unknown_marker": {"first_line_sha1": "sha"}}
        with mock.patch.object(routes, "build", return_value=unknown):
            routes.record(context(store), THREAD, {"id": 92}, "logged")
        self.assertEqual([row["type"] for row in store.events],
                         ["envelope.none", "envelope.unknown"])
        self.assertEqual(store.events[1]["first_line_sha1"], "sha")

    def test_invalid_envelope_logs_the_rejection(self):
        store = Store()
        env = {"type": "delivery"}
        with mock.patch.object(routes, "build", return_value=env), \
                mock.patch.object(envelope, "validate", return_value=(False, "bad")):
            routes.record(context(store), THREAD, {"id": 91}, "delivery")
        self.assertEqual(store.events[0]["type"], "envelope.rejected")
        self.assertEqual(store.events[0]["reason"], "bad")


if __name__ == "__main__":
    unittest.main()
