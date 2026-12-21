"""Public-input tests for the per-round session facts.

Three readers, and each test states the property a move must not lose:
an undeclared stream answers quietly (it is a configured state, not a fault),
a declared stream that cannot be read reports the fault instead of folding it
into an empty answer, and both caches are keyed per round - a changed file is
read again, an unchanged one is not.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from super_agent import session_events
from super_agent.engine_parts import session_round as round_facts
from super_agent.engine_parts import session_truth as truth

NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self):
        self.events = []
        self.index_error = ""

    def log_event(self, row):
        self.events.append(row)


class Host:
    """A stand-in for ``Engine``: the store, the stream resolver, the caches."""

    def __init__(self, *, stream=None, stream_error=None):
        self.store = Store()
        self._stream = stream
        self._stream_error_raised = stream_error
        self._session_map_cache = None
        self._session_state_cache = None
        self.degraded = False
        self._stream_error = ""
        self.declarations = 0

    def _session_stream(self):
        self.declarations += 1
        if self._stream_error_raised is not None:
            raise self._stream_error_raised
        if self._stream is None:
            raise session_events.SessionStreamNotConfigured("undeclared")
        return self._stream


class NoteStreamState(unittest.TestCase):
    def test_undeclared_stream_is_quiet(self):
        host = Host()
        self.assertEqual(round_facts.note_stream_state(host, lambda: NOW), "")
        self.assertFalse(host.degraded)
        self.assertEqual(host.store.events, [])

    def test_a_missing_segment_degrades_and_nags_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            host = Host(stream=(events, Path(tmp) / "sessions.json"))
            text = round_facts.note_stream_state(host, lambda: NOW)
        self.assertTrue(host.degraded)
        self.assertEqual(host._stream_error, text)
        self.assertTrue(text)
        self.assertEqual(len(host.store.events), 1)
        self.assertEqual(host.store.events[0]["type"], "session.stream_missing")

    def test_an_unreadable_segment_reports_the_encoding_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_bytes(b"\xff\xfe\x00 not utf-8")
            host = Host(stream=(events, Path(tmp) / "sessions.json"))
            text = round_facts.note_stream_state(host, lambda: NOW)
        self.assertTrue(host.degraded)
        self.assertIn("UTF-8", text + str(host.store.events[0]))

    def test_a_readable_empty_stream_is_not_a_fault(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text("", encoding="utf-8")
            host = Host(stream=(events, Path(tmp) / "sessions.json"))
            self.assertEqual(round_facts.note_stream_state(host, lambda: NOW), "")
        self.assertFalse(host.degraded)
        self.assertEqual(host.store.events, [])


class SessionMap(unittest.TestCase):
    def test_undeclared_stream_answers_empty_without_a_problem(self):
        host = Host()
        self.assertEqual(round_facts.session_map(host), ({}, ""))
        self.assertIsNone(host._session_map_cache)

    def test_an_explicit_path_is_read_without_the_stream_resolver(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text('{"qa": {"id": "session_x"}}', encoding="utf-8")
            host = Host()
            data, problem = round_facts.session_map(host, path)
        self.assertEqual(data, {"qa": {"id": "session_x"}})
        self.assertEqual(problem, "")
        self.assertEqual(host.declarations, 0)

    def test_an_unchanged_file_comes_from_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text('{"qa": {"id": "session_x"}}', encoding="utf-8")
            host = Host(stream=(Path(tmp) / "events.jsonl", path))
            first, _ = round_facts.session_map(host)
            stamp = host._session_map_cache[0]
            path.write_text('{"qa": {"id": "session_y"}}', encoding="utf-8")
            os.utime(path, ns=(stamp[1], stamp[1]))  # same size, same mtime
            second, _ = round_facts.session_map(host)
        self.assertEqual(first, {"qa": {"id": "session_x"}})
        self.assertEqual(second, {"qa": {"id": "session_x"}})
        self.assertEqual(host._session_map_cache[0], stamp)

    def test_a_changed_file_is_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text('{"qa": {"id": "session_x"}}', encoding="utf-8")
            host = Host(stream=(Path(tmp) / "events.jsonl", path))
            round_facts.session_map(host)
            host._session_map_cache = None          # a new round drops the cache
            path.write_text('{"qa": {"id": "session_y"}}', encoding="utf-8")
            data, _ = round_facts.session_map(host)
        self.assertEqual(data, {"qa": {"id": "session_y"}})

    def test_an_unreadable_map_keeps_its_problem_sentence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text("{ broken", encoding="utf-8")
            host = Host(stream=(Path(tmp) / "events.jsonl", path))
            data, problem = round_facts.session_map(host)
        self.assertEqual(data, {})
        self.assertIn("sessions.json", problem)

    def test_a_missing_file_is_empty_without_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = Host(stream=(Path(tmp) / "events.jsonl",
                                Path(tmp) / "never.json"))
            self.assertEqual(round_facts.session_map(host), ({}, ""))

    def test_the_cache_returns_a_copy_not_the_stored_dict(self):
        """The copy is shallow, as it always was: a top-level key must not leak."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            path.write_text('{"qa": {"id": "session_x"}}', encoding="utf-8")
            host = Host()
            first, _ = round_facts.session_map(host, path)
            first["added"] = "leak?"
            second, problem = round_facts.session_map(host, path)
        self.assertEqual(second, {"qa": {"id": "session_x"}})
        self.assertEqual(problem, "")


class SessionState(unittest.TestCase):
    def test_a_broken_stream_answers_empty_not_an_error(self):
        host = Host(stream_error=OSError("gone"))
        self.assertEqual(round_facts.session_state(host), {})
        self.assertEqual(host._session_state_cache, {})

    def test_the_answer_is_cached_for_the_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text("", encoding="utf-8")
            host = Host(stream=(events, Path(tmp) / "sessions.json"))
            first = round_facts.session_state(host)
            host.declarations = 0
            second = round_facts.session_state(host)
        self.assertIs(first, second)
        self.assertEqual(host.declarations, 0, "the cached answer read the stream again")

    def test_the_truth_module_answers_the_same_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text("", encoding="utf-8")
            self.assertEqual(set(truth.replay_state(events)), 
                             {"applied", "at", "keys", "released", "sessions",
                              "skipped"})


class DeclaredPaths(unittest.TestCase):
    def test_an_undeclared_stream_raises_the_named_error(self):
        host = SimpleNamespace(cfg={})
        with self.assertRaises(session_events.SessionStreamNotConfigured):
            round_facts.resolve_paths(host)

    def test_a_declared_root_becomes_the_two_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            root.mkdir()
            host = SimpleNamespace(cfg={"engine": {"session_state_dir": str(root)}})
            events, sessions = round_facts.resolve_paths(host)
        self.assertEqual(events.name, session_events.EVENTS_NAME)
        self.assertEqual(events.parent, root)
        self.assertEqual(sessions.parent, root)


class ArchivedStream(unittest.TestCase):
    def test_missing_and_present_are_different_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            host = Host(stream=(events, Path(tmp) / "sessions.json"))
            self.assertEqual(round_facts.archived_stream(host), ([], True))
            events.write_text("", encoding="utf-8")
            self.assertEqual(round_facts.archived_stream(host), ([], False))


class ReplayViews(unittest.TestCase):
    def test_both_views_read_the_declared_stream_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text("", encoding="utf-8")
            sessions = Path(tmp) / "sessions.json"
            sessions.write_text("{}", encoding="utf-8")
            host = Host(stream=(events, sessions))
            replay = round_facts.replay_sessions(host)
            report = round_facts.reconcile_sessions(host, server_sids=set())
        self.assertEqual(replay["events_path"], str(events))
        self.assertIn("keys_active", replay)
        self.assertEqual(report["ledger_error"], "")
        self.assertTrue(report["ok"])


if __name__ == "__main__":
    unittest.main()
