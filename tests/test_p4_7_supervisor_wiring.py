"""Public-context tests for the supervisor route's engine-side wiring.

What moved into :mod:`engine_parts.supervisor_route`: the identity context, the
malformed-sid notice, the undecidable-record row, and the two route/retry
contexts. The rules themselves (key order, retry candidacy) were already in
their modules; these tests pin the wiring a move must not lose:

* the malformed notice uses the *current* sid regex and the engine's own event
  tail, and never copies the sid into the row;
* ``undecidable`` writes one row per key and a second call stays silent;
* both contexts resolve the engine's methods at call time, so a replaced seam
  is still what runs.

Run: ``python -m pytest tests/test_p4_7_supervisor_wiring.py -q``
"""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent.engine_parts import supervisor_route as route

NOW = "2026-12-09T00:00:00+00:00"
MALFORMED = "not-a-session-id"


class Store:
    def __init__(self):
        self.events = []
        self.events_path = "events.jsonl"

    def log_event(self, row):
        self.events.append(row)

    def action_attempted(self, aid):
        return 0


class Engine:
    """A stand-in for ``Engine``: only the facts the wiring reads."""

    def __init__(self):
        self.store = Store()
        self.cfg = {"engine": {"supervisor_sid": MALFORMED}}
        self._undecidable_logged = set()
        self._session_map = lambda path=None: ({}, "")

    def _supervisor_sid(self, index=None):
        return "session_sup"

    def _note_undeliverable(self, *a, **k):
        return None

    def _route_action(self, *a, **k):
        return {}

    def _dispatch(self, action, **k):
        return {"dispatched": True}

    def _clear_route_refusal(self, *a):
        return None

    def _count_route_refusal(self, *a, **k):
        return None

    def _issue_state(self, issue):
        return "open"

    def _route_supervisor(self, *a, **k):
        return {"dispatched": True}


class MalformedNotice(unittest.TestCase):
    def test_a_short_sid_is_reported_without_the_sid_text(self):
        engine = Engine()
        route.note_malformed_sid(engine, {}, MALFORMED, lambda: NOW)
        self.assertEqual(len(engine.store.events), 1)
        row = engine.store.events[0]
        self.assertEqual(row["type"], route.supervisor_identity.SUPERVISOR_SID_MALFORMED_ROW)
        self.assertEqual(row["sid_len"], len(MALFORMED))
        self.assertNotIn(MALFORMED, str(row))

    def test_a_full_sid_reports_nothing(self):
        engine = Engine()
        full = "session_" + "a1b2c3d4-1111-2222-3333-444455556666"
        route.note_malformed_sid(engine, {}, full, lambda: NOW)
        self.assertEqual(engine.store.events, [])


class SupervisorSid(unittest.TestCase):
    def test_the_configured_sid_wins_and_is_reported_once(self):
        engine = Engine()
        self.assertEqual(route.supervisor_sid(engine, {}, lambda: NOW),
                         MALFORMED)
        self.assertEqual(len(engine.store.events), 1)

    def test_a_resolver_override_is_what_runs(self):
        engine = Engine()
        engine.cfg = {"engine": {}}
        engine._session_map = lambda path=None: (
            {"supervisor": {"id": "session_from_map"}}, "")
        with mock.patch.object(route.session_events, "resolve_sessions_path",
                               return_value="sessions.json"):
            self.assertEqual(route.supervisor_sid(engine, {}, lambda: NOW),
                             "session_from_map")


class UndecidableRows(unittest.TestCase):
    def test_one_row_per_key(self):
        engine = Engine()
        route.undecidable(engine, "t#1", 5, "per-key", lambda: NOW)
        route.undecidable(engine, "t#1", 5, "per-key", lambda: NOW)
        self.assertEqual(len(engine.store.events), 1)
        self.assertEqual(engine.store.events[0]["type"],
                         "route.supervisor_undecidable")
        self.assertEqual(engine.store.events[0]["to"], "supervisor")

    def test_a_second_key_is_its_own_row(self):
        engine = Engine()
        route.undecidable(engine, "t#1", 5, "key-a", lambda: NOW)
        route.undecidable(engine, "t#2", 6, "key-b", lambda: NOW)
        self.assertEqual(len(engine.store.events), 2)


class ContextsResolveAtCallTime(unittest.TestCase):
    def test_the_route_context_reads_the_host_seams(self):
        engine = Engine()
        marker = object()
        engine._route_action = marker
        ctx = route.route_context(engine, lambda: NOW)
        self.assertIs(ctx.store, engine.store)
        self.assertIs(ctx.route_action, marker)
        self.assertEqual(ctx.now(), NOW)

    def test_the_retry_context_keeps_the_host_undecidable_seam(self):
        engine = Engine()
        undecidable, routed = object(), object()
        engine._undecidable = undecidable
        engine._route_supervisor = routed
        ctx = route.retry_context(engine, lambda: NOW)
        self.assertIs(ctx.undecidable, undecidable)
        self.assertIs(ctx.route_supervisor, routed)


if __name__ == "__main__":
    unittest.main()
