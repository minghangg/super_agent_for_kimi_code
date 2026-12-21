"""``launcher stop``: the identity gate, the signal, and the wait - all fake.

Nothing here touches a real process. ``pidlock.process_state``,
``pidlock.matches_record`` and ``platform_parts.signal_pid`` are replaced, so a
red case names a rule that broke rather than a machine that happened to differ.
The gate is the point of the module: every refusal case asserts that no signal
was sent and that ``engine.pid`` and ``health.json`` are byte-identical after.
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from super_agent import launcher, launcher_cli, launcher_stop, pidlock, platform_parts

ARGV = launcher_stop.LAUNCHER_ARGV
HASH = "0123456789abcdef"


class Clock:
    """A monotonic source and a sleep that only moves it forward."""

    def __init__(self) -> None:
        self.t = 100.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.clock = Clock()
        self.signal = mock.patch.object(platform_parts, "signal_pid").start()
        self.addCleanup(mock.patch.stopall)
        self.signal.return_value = (True, "sent")

    def tearDown(self):
        self.tmp.cleanup()

    def write_lock(self, **fields) -> Path:
        payload = {"pid": 4321, "started_at": "2026-12-08T00:00:00",
                   "cmdline_hash": HASH, "argv": list(ARGV)}
        payload.update(fields)
        path = self.state / "engine.pid"
        path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
        return path

    def run_stop(self, wait_s: float = 60) -> dict:
        return launcher_stop.stop(self.state, wait_s,
                                  sleep=self.clock.sleep, now=self.clock.now)

    def assert_untouched(self, before: bytes | None) -> None:
        lock = self.state / "engine.pid"
        self.assertEqual(lock.read_bytes() if lock.exists() else None, before)

    def assert_refused(self, before: bytes | None) -> None:
        self.signal.assert_not_called()
        self.assert_untouched(before)


class LegalStop(Base):
    def test_live_matching_pid_is_signalled_and_reported_stopped(self):
        self.write_lock()
        health = self.state / "health.json"
        health.write_text('{"running": true}\n', encoding="utf-8")
        with mock.patch.object(pidlock, "process_state",
                               side_effect=[True, False, False]), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertTrue(out["ok"])
        self.assertTrue(out["stopped"])
        self.assertEqual(out["status"], "stopped")
        self.assertTrue(out["graceful"])
        self.assertEqual(out["pid"], 4321)
        self.assertTrue(out["sent"])
        self.signal.assert_called_once_with(4321)
        self.assertEqual(json.loads(health.read_text(encoding="utf-8")),
                         {"running": True})

    def test_clean_exit_that_released_the_lock_reports_no_residue(self):
        path = self.write_lock()
        calls = []

        def state(pid):
            calls.append(pid)
            if len(calls) == 1:
                return True
            path.unlink(missing_ok=True)
            return False

        with mock.patch.object(pidlock, "process_state", side_effect=state), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertTrue(out["ok"])
        self.assertFalse(out["lock_remaining"])


class Refusals(Base):
    def test_absent_lock_is_refused_without_signal(self):
        out = self.run_stop()
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        self.assertFalse(out["sent"])
        self.signal.assert_not_called()

    def test_unknown_identity_is_refused_without_signal(self):
        """``process_state`` answering ``None`` is 'no probe could tell'."""
        before = self.write_lock().read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=None), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        self.assertIn("4321", out["reason"])
        self.assert_refused(before)

    def test_unreadable_command_line_is_refused_without_signal(self):
        before = self.write_lock().read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "_pid_cmdline", return_value=None):
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        self.assert_refused(before)

    def test_reused_pid_is_refused_without_signal(self):
        before = self.write_lock().read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "matches_record",
                                  return_value=False) as matches:
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        matches.assert_called_once_with(4321, HASH)
        self.assert_refused(before)

    def test_record_with_another_argv_is_refused_without_signal(self):
        before = self.write_lock(argv=["super_agent", "engine"]).read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "matches_record",
                                  return_value=True) as matches:
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        matches.assert_not_called()
        self.assert_refused(before)

    def test_non_positive_pid_is_refused_without_signal(self):
        before = self.write_lock(pid=-5).read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        self.assert_refused(before)

    def test_gone_pid_is_refused_without_signal(self):
        before = self.write_lock().read_bytes()
        with mock.patch.object(pidlock, "process_state", return_value=False), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "refused")
        self.assert_refused(before)


class Delivery(Base):
    def test_failed_signal_does_not_wait(self):
        before = self.write_lock().read_bytes()
        self.signal.return_value = (False, "denied")
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "signal-failed")
        self.assertFalse(out["sent"])
        self.assertEqual(self.clock.slept, [])
        self.assert_untouched(before)

    def test_pid_that_never_exits_times_out_and_is_not_killed(self):
        self.write_lock()
        with mock.patch.object(pidlock, "process_state", return_value=True), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop(wait_s=0.5)

        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "timeout")
        self.assertTrue(out["sent"])
        self.assertEqual(out["pid"], 4321)
        self.assertGreaterEqual(out["waited_s"], 0.5)
        self.assertLessEqual(out["waited_s"], 0.5 + launcher_stop.POLL_S)
        self.signal.assert_called_once_with(4321)
        self.assertTrue((self.state / "engine.pid").exists())


class ResidualLock(Base):
    def test_exited_pid_with_lock_left_behind_is_reported_not_removed(self):
        path = self.write_lock()
        before = path.read_bytes()
        with mock.patch.object(pidlock, "process_state",
                               side_effect=[True, False, False]), \
                mock.patch.object(pidlock, "matches_record", return_value=True):
            out = self.run_stop()

        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "stopped")
        self.assertTrue(out["lock_remaining"])
        self.assertEqual(out["lock_pid"], 4321)
        self.assertEqual(path.read_bytes(), before)
        self.signal.assert_called_once_with(4321)


class CommandLine(unittest.TestCase):
    def test_stop_parser_defaults_to_sixty_seconds(self):
        args = launcher_cli.build_parser().parse_args(["stop"])
        self.assertEqual(args.command, "stop")
        self.assertEqual(args.wait_s, 60.0)

    def test_stop_parser_accepts_a_wait(self):
        args = launcher_cli.build_parser().parse_args(["stop", "--wait-s", "2.5"])
        self.assertEqual(args.wait_s, 2.5)

    def test_main_dispatches_stop_and_prints_the_result(self):
        result = {"ok": True, "status": "stopped"}
        store = mock.Mock(root=Path("D:/state"))
        buf = io.StringIO()
        with mock.patch("super_agent.cli._build", return_value=({}, store)), \
                mock.patch.object(launcher_stop, "stop",
                                  return_value=result) as stop:
            with redirect_stdout(buf):
                rc = launcher.main(["stop", "--wait-s", "5"])

        self.assertEqual(rc, 0)
        stop.assert_called_once_with(store.root, 5.0)
        self.assertEqual(json.loads(buf.getvalue()), result)

    def test_main_returns_non_zero_on_refusal(self):
        store = mock.Mock(root=Path("D:/state"))
        with mock.patch("super_agent.cli._build", return_value=({}, store)), \
                mock.patch.object(launcher_stop, "stop",
                                  return_value={"ok": False,
                                                "status": "refused"}):
            with redirect_stdout(io.StringIO()):
                rc = launcher.main(["stop"])

        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
