"""Public-context tests for supervisor identity and malformed-id reporting."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import supervisor_identity as identity

NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def context(cfg, **changes):
    values = {
        "cfg": cfg,
        "resolve_sessions": lambda cfg: "sessions.json",
        "session_map": lambda path=None: ({}, ""),
        "note_malformed": lambda index, sid: None,
        "log_event": lambda row: None,
        "now": lambda: NOW,
    }
    values.update(changes)
    return identity.SupervisorIdentityContext(**values)


class SupervisorSid(unittest.TestCase):
    def test_configured_sid_wins_without_reading_the_session_map(self):
        noted = []
        ctx = context(
            {"engine": {"supervisor_sid": " session_configured "}},
            resolve_sessions=lambda cfg: (_ for _ in ()).throw(
                AssertionError("session map resolver called")),
            note_malformed=lambda index, sid: noted.append(sid))
        self.assertEqual(identity.supervisor_sid(ctx, {}), "session_configured")
        self.assertEqual(noted, ["session_configured"])

    def test_undeclared_stream_is_an_empty_identity_not_a_fault(self):
        events = []
        ctx = context({}, resolve_sessions=lambda cfg: (_ for _ in ()).throw(
            OSError("not declared")), log_event=events.append)
        self.assertEqual(identity.supervisor_sid(ctx), "")
        self.assertEqual(events, [])

    def test_unreadable_map_is_logged_and_returns_no_identity(self):
        events = []
        ctx = context({}, session_map=lambda path=None: ({}, "read failed"),
                      log_event=events.append)
        self.assertEqual(identity.supervisor_sid(ctx), "")
        self.assertEqual(events, [{
            "type": "session_map.unreadable", "at": NOW,
            "where": "_supervisor_sid", "detail": "read failed"}])

    def test_keys_are_read_in_order_with_dict_and_bare_values(self):
        noted = []
        data = {"first": {}, "second": "session_second",
                "third": {"session": "session_third"}}
        ctx = context(
            {"engine": {"supervisor_keys": ["first", "second", "third"]}},
            session_map=lambda path=None: (data, ""),
            note_malformed=lambda index, sid: noted.append(sid))
        self.assertEqual(identity.supervisor_sid(ctx), "session_second")
        self.assertEqual(noted, ["session_second"])

    def test_one_string_key_is_accepted(self):
        ctx = context(
            {"engine": {"supervisor_keys": "only"}},
            session_map=lambda path=None: ({"only": {"id": "session_only"}}, ""))
        self.assertEqual(identity.supervisor_sid(ctx), "session_only")


class NoteMalformed(unittest.TestCase):
    def test_short_sid_warns_once_without_leaking_its_value(self):
        store = Store()
        index = {}
        for _ in range(2):
            identity.note_malformed(
                store, index, "session_short", full_sid=lambda sid: False,
                tail=lambda limit: [], now=lambda: NOW)
        self.assertEqual(len(store.events), 1)
        event = store.events[0]
        self.assertEqual(event["type"], identity.SUPERVISOR_SID_MALFORMED_ROW)
        self.assertEqual(event["sid_len"], len("session_short"))
        self.assertNotIn("session_short", str(event))

    def test_full_sid_and_existing_log_row_do_not_write(self):
        store = Store()
        identity.note_malformed(
            store, {}, "session_full", full_sid=lambda sid: True,
            tail=lambda limit: [], now=lambda: NOW)
        identity.note_malformed(
            store, {}, "session_short", full_sid=lambda sid: False,
            tail=lambda limit: [{"type": identity.SUPERVISOR_SID_MALFORMED_ROW}],
            now=lambda: NOW)
        self.assertEqual(store.events, [])


if __name__ == "__main__":
    unittest.main()
