"""#144: display in Asia/Shanghai, storage stays UTC.

Two claims are tested here, and they are different claims:

* the conversion is correct and forgiving - a bad timestamp prints as itself
  instead of taking a page down;
* nothing on the *storage* side moved. ``_expiry`` still hands back the stored
  UTC string, so every ``fromisoformat`` comparison in the repo keeps working
  and no lexical window check is silently off by eight hours.
"""
import unittest
from datetime import datetime, timezone
from unittest import mock

from super_agent import brief as brief_mod
from super_agent import config
from super_agent import reporter as rep
from super_agent import timefmt
from super_agent.engine import Engine
from super_agent.github_source import NullSource
from super_agent.store import Store

import json
import tempfile
from pathlib import Path

THREAD = "owner/demo#7"


class Conversion(unittest.TestCase):
    def test_utc_becomes_east_eight(self):
        self.assertEqual(timefmt.local("2026-11-28T18:18:35Z"), "11-29 02:18")

    def test_explicit_offset_is_accepted(self):
        self.assertEqual(timefmt.local("2026-11-28T18:18:35+00:00"), "11-29 02:18")

    def test_naive_stamp_is_read_as_utc_not_machine_local(self):
        # The engine writes UTC everywhere; reading a bare stamp as machine time
        # would make the same string mean two things on two machines.
        self.assertEqual(timefmt.local("2026-11-28T00:00:00"), "11-28 08:00")

    def test_bad_value_is_returned_unchanged(self):
        self.assertEqual(timefmt.local("not-a-time"), "not-a-time")

    def test_empty_values_are_empty(self):
        self.assertEqual(timefmt.local(None), "")
        self.assertEqual(timefmt.local(""), "")

    def test_epoch_seconds_are_converted(self):
        stamp = datetime(2026, 11, 28, 18, 18, 35, tzinfo=timezone.utc).timestamp()
        self.assertEqual(timefmt.epoch(stamp, fmt="%H:%M:%S"), "02:18:35")

    def test_epoch_rejects_unusable_values(self):
        for bad in (None, "", True, "abc"):
            self.assertEqual(timefmt.epoch(bad), "")

    def test_unknown_zone_is_a_named_failure(self):
        with self.assertRaises(timefmt.TimefmtError):
            timefmt.local("2026-11-28T00:00:00Z", tz="Mars/Olympus")

    def test_utc_zone_round_trips_the_stored_form(self):
        self.assertEqual(timefmt.local("2026-11-28T18:18:35Z", tz="UTC"),
                         "11-28 18:18")


class ConfigKey(unittest.TestCase):
    def test_default_is_east_eight(self):
        self.assertEqual(config.load(None)["display_tz"], "Asia/Shanghai")

    def test_unknown_zone_is_refused_at_load(self):
        with self.assertRaises(config.ConfigError):
            config.load(None, {"display_tz": "Mars/Olympus"})

    def test_sample_declares_the_key(self):
        """RULES §12: a new field lands in DEFAULTS and the sample together."""
        sample = Path(__file__).resolve().parent.parent / "config" / "sample.engine.json"
        data = json.loads(sample.read_text(encoding="utf-8"))
        self.assertEqual(data["display_tz"], config.DEFAULTS["display_tz"])


class StorageStaysUtc(unittest.TestCase):
    """The one rule that must not be broken by a later 'tidy-up'."""

    def test_expiry_keeps_the_stored_utc_string(self):
        now = datetime(2026, 11, 28, 19, 0, tzinfo=timezone.utc)
        expiry = rep._expiry("2026-11-28T18:18:35+00:00", now)
        self.assertEqual(expiry["at"], "2026-11-28T18:18:35+00:00")
        self.assertNotIn("+08:00", expiry["at"])

    def test_expiry_never_emits_a_non_utc_offset(self):
        now = datetime(2026, 11, 28, 19, 0, tzinfo=timezone.utc)
        for raw in ("2026-11-28T18:18:35Z", "2026-11-28T18:18:35+00:00",
                    datetime(2026, 11, 28, 18, 18, 35,
                             tzinfo=timezone.utc).timestamp()):
            expiry = rep._expiry(raw, now)
            self.assertTrue(expiry["at"].endswith("+00:00"), expiry["at"])


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir(parents=True)
        self.store = Store(self.state)

    def tearDown(self):
        self._tmp.cleanup()

    def cfg(self, **over):
        base = {"role": "supervisor", "github": {"source": "none"},
                "store": {"max_event_lines": 1000, "max_outbox_lines": 1000}}
        base.update(over)
        return config.load(None, base)


class ReporterPage(_Base):
    def report(self, **cfg_over):
        engine = Engine(self.cfg(**cfg_over), self.store, NullSource())
        return rep.collect(engine)

    def test_item_stamp_is_local(self):
        self.store.save_index({"version": 1, "meta": {}, "assignments": {},
                               "issues": {THREAD: {
                                   "needs_person": [{"comment_id": 11,
                                                     "reason": "x",
                                                     "at": "2026-11-28T18:18:35Z"}]}}})
        page = rep.render(self.report())
        self.assertIn("11-29 02:18", page)
        self.assertNotIn("2026-11-28T18:18:35Z", page)

    def test_display_tz_utc_reproduces_the_stored_form(self):
        self.store.save_index({"version": 1, "meta": {}, "assignments": {},
                               "issues": {THREAD: {
                                   "needs_person": [{"comment_id": 11,
                                                     "reason": "x",
                                                     "at": "2026-11-28T18:18:35Z"}]}}})
        page = rep.render(self.report(display_tz="UTC"))
        self.assertIn("11-28 18:18", page)

    def test_health_line_is_local(self):
        (self.state / "health.json").write_text(json.dumps({
            "pid": 4242, "mode": "assist", "phase": "running",
            "last_loop_at": "2026-11-28T18:18:35+00:00",
            "degraded": False, "last_error": "", "running": True}),
            encoding="utf-8")
        page = rep.render(self.report())
        self.assertIn("11-29 02:18", page)

    def test_page_header_is_local(self):
        report = self.report()
        report["at"] = "2026-11-28T18:18:35+00:00"
        self.assertIn("at=11-29 02:18", rep.render(report))


class BriefHealth(_Base):
    def test_last_loop_at_is_local(self):
        (self.state / "health.json").write_text(json.dumps({
            "pid": 4242, "mode": "assist",
            "last_loop_at": "2026-11-08T04:00:00+00:00",
            "last_successful_action_at": None, "active_assignments": 0,
            "degraded": False, "last_error": "", "running": True}),
            encoding="utf-8")
        (self.state / "index.json").write_text(json.dumps(
            {"version": 1, "meta": {}, "issues": {}, "assignments": {}}),
            encoding="utf-8")
        out = brief_mod.build_brief(self.cfg(), self.store)
        text = brief_mod.render(out)
        self.assertIn("last_loop_at=11-08 12:00", text)


class DoctorProcess(unittest.TestCase):
    """doctor's process line is a display surface too."""

    def test_stopped_line_is_local(self):
        from super_agent.engine_parts import doctor as doctor_mod

        class Store:
            health_path = Path("health.json")
            pid_path = Path("engine.pid")

        with mock.patch.object(doctor_mod.health, "read", return_value={
                "running": False, "last_loop_at": "2026-11-28T18:18:35+00:00",
                "pid": 4242}), \
             mock.patch.object(Path, "read_text", side_effect=OSError):
            _name, ok, detail, _level, label = doctor_mod.process(Store())
        self.assertTrue(ok)
        self.assertEqual(label, "process-dead")
        self.assertIn("11-29 02:18", detail)
