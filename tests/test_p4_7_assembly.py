"""P4-7: the engine constructor assembles, ``engine_parts.assembly`` decides.

What these cases pin is the seam the move created, and the three behaviours the
move could silently break:

* ``read_settings`` parses the ``cfg`` slice exactly as the constructor used to
  (observe => dispatch off; only a literal ``False`` turns the archive
  cross-check off; markers lowered; defaults fresh per call);
* ``build_projects`` prefers the injected gate, returns ``None`` when no path is
  configured **without touching the store**, and puts the last-good cache under
  the store root - not beside the tracked config file;
* ``build_archived_state`` resolves every reader **at call time**, so replacing
  ``engine._archived_stream``, ``engine._session_api`` or
  ``engine.archived_crosscheck`` after construction still changes the answer.

The last class drives a real ``Engine`` for exactly that reason: a snapshot of
the bound method at construction would pass the unit cases and still break every
test that patches an engine instance.

Run: ``python -m pytest tests/test_p4_7_assembly.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import session_events
from super_agent.allowlist import ProjectAllowlist
from super_agent.engine import Engine
from super_agent.engine_parts import assembly as asm

GOOD = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".",
                 "mode": "observe", "creation_mode": "pm_created",
                 "issues": [1], "actions": ["collect"],
                 "max_active_writers": 1},
    },
}

LIVE = {"type": session_events.CREATED, "sid": "session_live",
        "key": "wk-probe", "at": "2026-12-09T00:00:00+00:00"}
DEAD = {"type": session_events.ARCHIVED, "sid": "session_dead",
        "at": "2026-12-09T00:00:01+00:00"}


class _RefusingStore:
    """Any attribute read is a defect: construction must not need the store."""

    def __getattr__(self, name):
        raise AssertionError(f"construction touched store.{name}")


class _Store:
    def __init__(self, root: Path):
        self.root = root
        self.events: list[dict] = []

    def log_event(self, row: dict) -> None:
        self.events.append(row)

    @property
    def events_path(self) -> Path:
        return self.root / "events.jsonl"

    def types(self) -> list[str]:
        return [row.get("type") for row in self.events]


class ReadSettings(unittest.TestCase):
    def test_observe_disables_dispatch_and_anything_else_enables_it(self):
        self.assertFalse(asm.read_settings({"mode": "observe"}).dispatch_enabled)
        self.assertTrue(asm.read_settings({"mode": "assist"}).dispatch_enabled)
        # An absent mode is observe: the engine's default is the safe one.
        self.assertEqual(asm.read_settings({}).mode, "observe")
        self.assertFalse(asm.read_settings({}).dispatch_enabled)

    def test_only_a_literal_false_turns_the_crosscheck_off(self):
        self.assertTrue(asm.read_settings({}).archived_crosscheck)
        self.assertTrue(asm.read_settings(
            {"engine": {"archived_crosscheck": "true"}}).archived_crosscheck)
        self.assertFalse(asm.read_settings(
            {"engine": {"archived_crosscheck": False}}).archived_crosscheck)

    def test_markers_are_lowered_and_default_when_absent(self):
        cfg = {"engine": {"escalation_markers": ["[DECISION]", "[Blocked]"]}}
        self.assertEqual(asm.read_settings(cfg).markers, ["[decision]", "[blocked]"])
        self.assertEqual(asm.read_settings({}).markers,
                         ["[decision]", "[blocked]"])

    def test_each_call_builds_its_own_marker_list(self):
        first = asm.read_settings({})
        second = asm.read_settings({})
        first.markers.append("[late]")
        self.assertNotIn("[late]", second.markers)

    def test_the_other_engine_fields_keep_their_parsing(self):
        cfg = {"role": "worker",
               "engine": {"allowlist": ["issue_comment.created"],
                          "cooldown_s": 30,
                          "creation_mode": "pm_created"}}
        settings = asm.read_settings(cfg)
        self.assertEqual(settings.role, "worker")
        self.assertEqual(settings.allowlist, {"issue_comment.created"})
        self.assertEqual(settings.cooldown_s, 30.0)
        self.assertIsInstance(settings.cooldown_s, float)
        self.assertEqual(settings.creation_mode, "pm_created")
        self.assertEqual(asm.read_settings({}).creation_mode, "pm_created")


class BuildProjects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps(GOOD), encoding="utf-8")
        self.store_root = self.root / "state"
        self.store_root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_injected_gate_wins(self):
        injected = ProjectAllowlist(self.allow)
        out = asm.build_projects(
            injected, {"project_allowlist": str(self.allow)},
            store_root=lambda: self.store_root)
        self.assertIs(out, injected)

    def test_no_configured_path_means_no_gate_and_no_store_read(self):
        def refuse():
            raise AssertionError("store root must not be read without a path")

        self.assertIsNone(asm.build_projects(None, {}, store_root=refuse))
        self.assertIsNone(asm.build_projects(
            None, {"project_allowlist": "   "}, store_root=refuse))

    def test_the_last_good_cache_lives_under_the_store_root(self):
        out = asm.build_projects(
            None, {"project_allowlist": str(self.allow)},
            store_root=lambda: self.store_root)
        self.assertIsInstance(out, ProjectAllowlist)
        self.assertEqual(out.cache_path,
                         self.store_root / asm.CACHE_NAME)
        self.assertIn("demo", out.data["projects"], "the file was loaded")


class _Api:
    def __init__(self, info=None, raises=None):
        self.info = info or {}
        self.raises = raises
        self.asked: list[str] = []

    def session_info(self, sid):
        self.asked.append(sid)
        if self.raises is not None:
            raise self.raises
        return dict(self.info.get(sid) or {})


def _hooks(cell, log, *, stream=None, events_path=None):
    return asm.ArchivedHooks(
        stream=stream or (lambda: ([LIVE, DEAD], False)),
        session_api=lambda: cell["api"],
        log=lambda: log,
        crosscheck=lambda: cell["crosscheck"],
        events_path=events_path or (lambda: None))


class BuildArchivedState(unittest.TestCase):
    def setUp(self):
        self.rows: list[dict] = []
        self.cell = {"api": _Api(), "crosscheck": True}

    def test_construction_calls_no_reader(self):
        calls: list[str] = []

        def stream():
            calls.append("stream")
            return [], False

        state = asm.build_archived_state(asm.ArchivedHooks(
            stream=stream,
            session_api=lambda: calls.append("api") or _Api(),
            log=lambda: calls.append("log"),
            crosscheck=lambda: calls.append("crosscheck") or True,
            events_path=lambda: calls.append("events_path")))
        self.assertEqual(calls, [])
        self.assertIsNone(state.snapshot)

    def test_the_stream_answer_decides_live_and_archived(self):
        state = asm.build_archived_state(
            _hooks(self.cell, self.rows.append))
        self.assertFalse(state.sid_archived("session_live"))
        self.assertTrue(state.sid_archived("session_dead"))
        self.assertEqual(self.cell["api"].asked, ["session_live"],
                         "only the sid the stream calls live is asked about")

    def test_the_session_api_is_read_at_call_time_not_at_construction(self):
        state = asm.build_archived_state(
            _hooks(self.cell, self.rows.append,
                   stream=lambda: ([LIVE], False)))
        self.cell["api"] = _Api({"session_live": {"archived": True}})
        self.assertTrue(state.sid_archived("session_live"))
        self.assertEqual(self.cell["api"].asked, ["session_live"])

    def test_the_crosscheck_switch_is_read_at_call_time(self):
        state = asm.build_archived_state(
            _hooks(self.cell, self.rows.append,
                   stream=lambda: ([LIVE], False)))
        self.cell["crosscheck"] = False
        self.assertFalse(state.sid_archived("session_live"))
        self.assertEqual(self.cell["api"].asked, [])
        self.assertEqual([r["type"] for r in self.rows],
                         ["engine.crosscheck_disabled"])

    def test_a_crosscheck_disabled_trace_is_written_once_per_object(self):
        state = asm.build_archived_state(
            _hooks(self.cell, self.rows.append,
                   stream=lambda: ([LIVE], False)))
        self.cell["crosscheck"] = False
        state.sid_archived("session_live")
        state.reset_round()
        state.sid_archived("session_live")
        self.assertEqual([r["type"] for r in self.rows],
                         ["engine.crosscheck_disabled"])

    def test_an_unreachable_server_fails_closed_and_uses_the_fault_hooks(self):
        seen: list[BaseException] = []
        state = asm.build_archived_state(asm.ArchivedHooks(
            stream=lambda: ([LIVE], False),
            session_api=lambda: _Api(raises=OSError("socket closed")),
            log=lambda: self.rows.append,
            crosscheck=lambda: True,
            events_path=lambda: None,
            fault_line=lambda exc: seen.append(exc) or "one line",
            fault_fatal=lambda exc: False))
        self.assertTrue(state.sid_archived("session_live"))
        self.assertEqual(len(seen), 1)
        self.assertEqual(state.fault, "one line")
        self.assertFalse(state.fatal)
        self.assertIn("assignment.archived_unreachable",
                      [r["type"] for r in self.rows])

    def test_the_default_fault_hooks_classify_a_socket_error_as_fatal(self):
        state = asm.build_archived_state(asm.ArchivedHooks(
            stream=lambda: ([LIVE], False),
            session_api=lambda: _Api(raises=OSError("socket closed")),
            log=lambda: self.rows.append,
            crosscheck=lambda: True,
            events_path=lambda: None))
        state.sid_archived("session_live")
        self.assertTrue(state.fault, "the default fault_line must describe it")
        self.assertTrue(state.fatal)

    def test_refusal_memory_reads_the_event_log_through_the_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text(json.dumps({
                "type": "dispatch.archived_sid", "sid": "session_dead",
                "action": "bus_inject", "assignment": "asg_1"}) + "\n",
                encoding="utf-8")
            state = asm.build_archived_state(
                _hooks(self.cell, self.rows.append, events_path=lambda: path))
            state.note_refusal("session_dead",
                               {"kind": "bus_inject", "assignment_id": "asg_1"})
            self.assertEqual(self.rows, [], "already recorded once, not twice")


class TheEngineStillLateBinds(unittest.TestCase):
    """The engine hands over callables, so an instance override still runs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = _Store(self.root)
        self.cfg = {"mode": "observe", "role": "",
                    "engine": {"archived_crosscheck": True}}

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self) -> Engine:
        return Engine(self.cfg, self.store, None)

    def test_construction_does_not_need_the_store(self):
        engine = Engine(self.cfg, _RefusingStore(), None)
        self.assertIsNone(engine.projects)
        self.assertIsNone(engine._archived.snapshot)

    def test_the_constructor_assigns_exactly_what_read_settings_returns(self):
        engine = self.engine()
        settings = asm.read_settings(self.cfg)
        self.assertEqual(engine.mode, settings.mode)
        self.assertEqual(engine.dispatch_enabled, settings.dispatch_enabled)
        self.assertEqual(engine.role, settings.role)
        self.assertEqual(engine.allowlist, settings.allowlist)
        self.assertEqual(engine.cooldown_s, settings.cooldown_s)
        self.assertEqual(engine.markers, settings.markers)
        self.assertEqual(engine.creation_mode, settings.creation_mode)
        self.assertEqual(engine.archived_crosscheck,
                         settings.archived_crosscheck)

    def test_a_replaced_stream_is_what_answers(self):
        engine = self.engine()
        engine.session_api = _Api({"session_live": {"archived": False}})
        engine._archived_stream = lambda: ([LIVE, DEAD], False)
        self.assertFalse(engine._sid_archived("session_live"))
        self.assertTrue(engine._sid_archived("session_dead"))

    def test_a_replaced_session_api_method_is_what_answers(self):
        engine = self.engine()
        api = _Api({"session_live": {"archived": True}})
        engine._archived_stream = lambda: ([LIVE], False)
        engine._session_api = lambda: api
        self.assertTrue(engine._sid_archived("session_live"))
        self.assertEqual(api.asked, ["session_live"])

    def test_an_injected_session_api_attribute_is_what_answers(self):
        engine = self.engine()
        api = _Api({"session_live": {"archived": True}})
        engine._archived_stream = lambda: ([LIVE], False)
        engine.session_api = api
        self.assertTrue(engine._sid_archived("session_live"))
        self.assertEqual(api.asked, ["session_live"])

    def test_a_flipped_crosscheck_switch_is_what_answers(self):
        engine = self.engine()
        api = _Api()
        engine._archived_stream = lambda: ([LIVE], False)
        engine.session_api = api
        engine.archived_crosscheck = False
        self.assertFalse(engine._sid_archived("session_live"))
        self.assertEqual(api.asked, [])
        self.assertEqual(self.store.types(), ["engine.crosscheck_disabled"])

    def test_the_probe_readers_still_come_from_the_archived_state(self):
        engine = self.engine()
        engine._archived_stream = lambda: ([LIVE], False)
        engine.session_api = _Api(raises=OSError("socket closed"))
        engine._sid_archived("session_live")
        self.assertTrue(engine._probe_fault)
        self.assertTrue(engine._probe_fatal)

    def test_an_injected_project_gate_and_the_store_root_cache_both_work(self):
        allow = self.root / "allowlist.json"
        allow.write_text(json.dumps(GOOD), encoding="utf-8")
        injected = ProjectAllowlist(allow)
        with_injected = Engine(self.cfg, self.store, None,
                               project_allowlist=injected)
        self.assertIs(with_injected.projects, injected)

        from_config = {"mode": "observe", "role": "",
                       "engine": {"project_allowlist": str(allow)}}
        engine = Engine(from_config, self.store, None)
        self.assertEqual(engine.projects.cache_path,
                         self.store.root / asm.CACHE_NAME)


if __name__ == "__main__":
    unittest.main()
