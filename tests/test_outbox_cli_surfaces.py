"""An unreadable ``outbox_state.json`` must not become a traceback or a clean page.

Three exposed surfaces, one rule: the fault is reported with its file and its
reason, the exit code is non-zero, and the file keeps its bytes.

* ``doctor`` - ``outbox_check`` / ``waiting_person_check`` used to call
  ``stuck_outbox`` / ``waiting_person`` directly, so ``OutboxRefused`` escaped
  as a stack trace. Each check now answers a bounded ``fail`` line and names the
  file; the run still exits 1.
* ``status --outbox`` - the same read escaped through ``Engine.status``. It now
  prints a bounded line on stderr and exits 6, the outbox code.
* ``cli`` main - only ``IndexRefused`` and ``ConfigError`` had a handler. An
  ``OutboxRefused`` reaching ``main`` is now reported like ``IndexRefused`` with
  its own code (6) and a repair hint, never a traceback. The recovery path
  wraps the refusal in a result dict, so that branch is pinned separately.

The failure is made **after** ``Store`` is constructed: ``check_migration``
already refuses a broken file at startup, and that is a different refusal.

Run: ``python -m pytest tests/test_outbox_cli_surfaces.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, cli, config
from super_agent.engine import Engine
from super_agent.engine_parts import doctor as doctor_mod
from super_agent.github_source import NullSource
from super_agent.store import Store

GOOD = {
    "version": 1,
    "actions": {},
    "attempts": {},
}


def _cfg() -> dict:
    return config.load(None, {"role": "supervisor", "github": {"source": "none"},
                              "store": {"max_event_lines": 1000,
                                        "max_outbox_lines": 1000}})


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.store = Store(self.state)
        self.path = self.store.outbox_state_path
        self._saved = {k: os.environ.get(k) for k in (
            agent_config.ENV_FILE, "SAFKC_WORKBENCH")}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def break_outbox(self, payload: bytes = b"[]") -> bytes:
        self.path.write_bytes(payload)
        return self.path.read_bytes()

    def engine(self) -> Engine:
        return Engine(_cfg(), self.store, NullSource())

    def run_cli(self, argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class DoctorReportsInsteadOfRaising(Base):
    """Each check answers a bounded line; the engine still says ``fail``."""

    def test_outbox_check_reports_the_file_and_reason(self):
        self.break_outbox()
        name, ok, detail, level, label = doctor_mod.outbox_check(self.store)
        self.assertEqual(name, "outbox")
        self.assertFalse(ok)
        self.assertEqual(level, "fail")
        self.assertEqual(label, "outbox-unreadable")
        self.assertIn("outbox_state.json", detail)
        self.assertIn("list", detail)
        self.assertLess(len(detail), 400, "the line stays bounded")

    def test_waiting_person_check_reports_the_file_and_reason(self):
        self.break_outbox(b'{"version": 1, "actions": ')
        name, ok, detail, level, label = doctor_mod.waiting_person_check(self.store)
        self.assertEqual(name, "waiting-person")
        self.assertFalse(ok)
        self.assertEqual(level, "fail")
        self.assertEqual(label, "outbox-unreadable")
        self.assertIn("outbox_state.json", detail)
        self.assertIn("JSONDecodeError", detail)

    def test_a_healthy_outbox_is_unchanged(self):
        self.path.write_text(json.dumps(GOOD), encoding="utf-8")
        self.assertTrue(doctor_mod.outbox_check(self.store)[1])
        self.assertTrue(doctor_mod.waiting_person_check(self.store)[1])

    def test_engine_doctor_does_not_raise_and_fails(self):
        before = self.break_outbox()
        report = self.engine().doctor()
        labels = {c["label"] for c in report["checks"]}
        self.assertIn("outbox-unreadable", labels)
        self.assertEqual(self.path.read_bytes(), before)

    def test_cli_doctor_exits_one_without_a_traceback(self):
        before = self.break_outbox()
        rc, out, err = self.run_cli(
            ["doctor", "--state-dir", str(self.state)])
        self.assertEqual(rc, 1)
        self.assertIn("outbox-unreadable", out)
        self.assertIn("outbox_state.json", out)
        self.assertNotIn("Traceback", out + err)
        self.assertEqual(self.path.read_bytes(), before)


class StatusOutboxIsBounded(Base):
    """``status --outbox`` reads the state; it must not raise out of ``main``."""

    def test_engine_status_raises_the_typed_refusal(self):
        from super_agent.outbox_guard import OutboxRefused
        self.break_outbox()
        with self.assertRaises(OutboxRefused):
            self.engine().status(outbox=True)

    def test_cli_status_exits_six_with_a_bounded_line(self):
        before = self.break_outbox()
        rc, out, err = self.run_cli(
            ["status", "--outbox", "--state-dir", str(self.state)])
        self.assertEqual(rc, 6)
        self.assertIn("outbox unreadable", err)
        self.assertIn("outbox_state.json", err)
        self.assertNotIn("Traceback", out + err)
        self.assertEqual(self.path.read_bytes(), before)

    def test_plain_status_without_outbox_is_unaffected(self):
        self.break_outbox()
        rc, _out, err = self.run_cli(["status", "--state-dir", str(self.state)])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("outbox unreadable", err)


class CliMainHandlesTheRefusal(Base):
    """The main exit prints a repair hint and returns 6, not a traceback."""

    def test_main_reports_outbox_refused(self):
        from super_agent import outbox_guard

        path = self.state / "outbox_state.json"

        def boom(_args):
            raise outbox_guard.OutboxRefused(
                outbox_guard.CORRUPT, path, "top-level is list, not an object")

        saved = cli.cmd_status
        cli.cmd_status = boom
        try:
            rc, out, err = self.run_cli(["status"])
        finally:
            cli.cmd_status = saved
        self.assertEqual(rc, 6)
        self.assertIn("outbox refused", err)
        self.assertIn("outbox_state.json", err)
        self.assertIn("duplicate send", err)
        self.assertNotIn("Traceback", out + err)

    def test_recovery_refusal_names_the_file_and_exits_six(self):
        rc, out, err = self.run_cli(
            ["once", "--mode", "observe", "--source", "none",
             "--state-dir", str(self.state)])
        self.assertEqual(rc, 0, err)  # a fresh root still starts
        before = self.break_outbox()
        rc, out, err = self.run_cli(
            ["once", "--mode", "observe", "--source", "none",
             "--state-dir", str(self.state)])
        self.assertEqual(rc, 6)
        self.assertIn("outbox refused", err)
        self.assertIn("outbox_state.json", err)
        self.assertNotIn("Traceback", out + err)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
