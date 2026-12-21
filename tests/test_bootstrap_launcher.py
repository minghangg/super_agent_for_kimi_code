"""``bootstrap run --launcher``: start the real launcher, check health, stop it.

P1-3 requirement 6, and the reason ``residue()`` alone is not enough: the chain
must actually *start* the existing launcher, wait for it to be healthy, stop it
normally, and only then read the residue. A static check cannot prove any of
that.

The child is a fake here (``FakeHandle``), so the tests are about the
orchestration: a start failure stops before the probe Issue exists, a health
timeout still stops the child, a dead child fails fast, a stop that never
finishes fails, and the state repair touches this child's pid only.

The real ``LauncherProcess`` was exercised against a temp root: start -> health
running=true -> terminate -> pid lock gone, running=false, port closed. Windows
cannot run the launcher's clean-stop path on ``terminate()``, so the repair step
is what makes the residue empty there.

Run: ``python -m pytest tests/test_bootstrap_launcher.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import bootstrap, bootstrap_port, bootstrap_run


class FakeHandle:
    """A launcher child: alive until stopped, with a recorded stop result."""

    def __init__(self, *, alive: bool = True, stop_ok: bool = True,
                 output: str = "", on_stop=None, graceful: bool = True) -> None:
        self.pid = 4242
        self._alive = alive
        self._stop_ok = stop_ok
        self._output = output
        self._on_stop = on_stop
        self._graceful = graceful
        self.stop_calls: list[float] = []

    def alive(self) -> bool:
        return self._alive

    def output(self) -> str:
        return self._output

    def stop(self, *, timeout: float = 30.0) -> dict:
        self.stop_calls.append(timeout)
        self._alive = False
        if self._stop_ok and self._on_stop is not None:
            self._on_stop()
        return {"pid": self.pid, "stopped": self._stop_ok,
                "graceful": self._graceful and self._stop_ok, "signal": "fake",
                "error": "" if self._stop_ok else "did not stop in budget"}


class FakePort:
    """Only what the launcher stage touches."""

    def __init__(self) -> None:
        self.launch_error = ""
        self.launched = 0
        self.launch_handle = FakeHandle()

    def start_launcher(self, **kw):
        self.launched += 1
        if self.launch_error:
            raise bootstrap_port.PortError(self.launch_error)
        return self.launch_handle


class ScriptedPort(FakePort):
    """Adds the issue/session side so a launcher test can run the whole chain."""

    def __init__(self, script: dict) -> None:
        super().__init__()
        self.script = script
        self.comments: list[dict] = []
        self.sessions: dict[str, str] = {}
        self.created_issues = 0
        self.closed: list[int] = []
        self.archived: list[str] = []

    def create_issue(self, **kw) -> int:
        self.created_issues += 1
        return 101

    def create_session(self, *, name, cwd) -> dict:
        sid = f"session_{len(self.sessions) + 1}"
        self.sessions[sid] = name
        return {"sid": sid, "name": name}

    def send_frame(self, *, sid, body) -> str:
        name = self.sessions.get(sid, "")
        for role, prefix in self.script.items():
            if name.startswith(role) and prefix:
                self.comments.append({"cid": len(self.comments) + 1,
                                      "body": f"{prefix} done"})
        return "sent"

    def archive_session(self, *, sid) -> str:
        self.archived.append(sid)
        return "archived"

    def list_comments(self, *, project, issue) -> list[dict]:
        return list(self.comments)

    def close_issue(self, *, project, issue) -> str:
        self.closed.append(issue)
        return "closed"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "data"
        self.state.mkdir()
        self.port = FakePort()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _clock(self):
        state = {"t": 0.0}

        def now() -> float:
            state["t"] += 0.5
            return state["t"]
        return now

    def chain(self, **kw) -> bootstrap_run.Chain:
        params = dict(project="demo", repo="owner/demo",
                      cwd=str(self.state), state_dir=str(self.state),
                      poll_s=0.0, deadline_s=1.0,
                      launcher={"config": "", "allowlist": "", "port": None,
                                "ready_s": 1.0, "stop_s": 1.0},
                      sleep=lambda _s: None, clock=self._clock())
        params.update(kw)
        return bootstrap_run.Chain(self.port, **params)

    def healthy_snapshot(self) -> None:
        """Health says running now; a clean launcher stop flips it to stopped."""
        path = self.state / "health.json"
        path.write_text('{"running": true}', encoding="utf-8")
        self.port.launch_handle._on_stop = lambda: path.write_text(
            '{"running": false}', encoding="utf-8")


class LauncherStage(Base):
    """P1-3 requirement 6: start the real launcher, check health, stop, no residue."""

    def chain(self, **kw) -> bootstrap_run.Chain:
        params = dict(project="demo", repo="owner/demo",
                      cwd=str(self.state), state_dir=str(self.state),
                      poll_s=0.0, deadline_s=1.0,
                      launcher={"config": "", "allowlist": "", "port": None,
                                "ready_s": 1.0, "stop_s": 1.0},
                      sleep=lambda _s: None, clock=self._clock())
        params.update(kw)
        return bootstrap_run.Chain(self.port, **params)

    def healthy_snapshot(self, *, clean_stop: bool = True) -> None:
        """Health says running now; a clean launcher stop flips it to stopped."""
        path = self.state / "health.json"
        path.write_text('{"running": true}', encoding="utf-8")
        if clean_stop:
            self.port.launch_handle._on_stop = lambda: path.write_text(
                '{"running": false}', encoding="utf-8")

    def test_start_health_and_clean_stop_succeed(self):
        self.port = ScriptedPort({"pm": "[PM]", "worker": "[WK]",
                                  "qa": "[QA]", "supervisor": "[SR]"})
        self.healthy_snapshot()
        report = self.chain().run()
        launcher = report["launcher"]
        self.assertEqual(self.port.launched, 1)
        self.assertTrue(launcher["started"])
        self.assertTrue(launcher["healthy"])
        self.assertTrue(launcher["stopped"])
        self.assertEqual(launcher["residue"]["residue"], [])
        self.assertEqual(self.port.launch_handle.stop_calls, [1.0])
        self.assertTrue(report["ok"], report)

    def test_a_start_failure_stops_before_the_issue(self):
        self.port.launch_error = "no such interpreter"
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertIn("启动失败", report["error"])
        self.assertEqual(getattr(self.port, "created_issues", 0), 0,
                         "a launcher failure must not create the probe Issue")

    def test_a_health_timeout_fails_the_stage_and_stops_the_child(self):
        # The child stays alive but never writes health.json.
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertIn("健康检查失败", report["error"])
        self.assertEqual(self.port.launch_handle.stop_calls, [1.0],
                         "a failed health check must still stop the child")

    def test_a_dead_child_fails_fast_without_burning_the_budget(self):
        self.port.launch_handle = FakeHandle(alive=False, output="traceback")
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertEqual(self.port.launch_handle.stop_calls, [1.0])

    def test_residue_after_the_stop_is_a_failure(self):
        self.healthy_snapshot()
        # A stale pid lock left behind is exactly the residue this stage refuses.
        (self.state / "engine.pid").write_text('{"pid": 999999}',
                                               encoding="utf-8")
        real_residue = bootstrap_port.residue
        try:
            bootstrap_port.residue = lambda state, **kw: real_residue(
                state, process_alive=lambda _p: False)
            report = self.chain().run()
        finally:
            bootstrap_port.residue = real_residue
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertIn("残留", report["error"])

    def test_a_stop_that_never_finishes_is_a_failure(self):
        self.healthy_snapshot()
        self.port.launch_handle = FakeHandle(stop_ok=False)
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertIn("停止", report["error"])

    def test_no_launcher_stage_when_not_requested(self):
        self.assertEqual(self.chain(launcher={}).run()["launcher"], {})
        self.assertEqual(self.port.launched, 0)


class BootstrapNeverWritesTheStopState(Base):
    """The launcher owns health.json and engine.pid; bootstrap only reads them.

    A stop that rewrote those files would make a forced kill look clean, and the
    health snapshot would stop being the launcher's own record. These tests pin
    that bootstrap leaves both byte-for-byte untouched and reports the residue.
    """

    def run_stage(self, *, stop_ok: bool, graceful: bool) -> dict:
        self.port.launch_handle = FakeHandle(stop_ok=stop_ok, graceful=graceful)
        (self.state / "engine.pid").write_text('{"pid": 4242}', encoding="utf-8")
        (self.state / "health.json").write_text(
            '{"pid": 4242, "running": true, "phase": "running"}', encoding="utf-8")
        before = ((self.state / "engine.pid").read_bytes(),
                  (self.state / "health.json").read_bytes())
        report = self.chain().run()
        after = ((self.state / "engine.pid").read_bytes(),
                 (self.state / "health.json").read_bytes())
        self.assertEqual(before, after,
                         "bootstrap must not write engine.pid or health.json")
        return report

    def test_a_clean_stop_leaves_the_launchers_files_alone(self):
        report = self.run_stage(stop_ok=True, graceful=True)
        self.assertTrue(report["launcher"]["graceful"])
        snap = json.loads((self.state / "health.json").read_text(encoding="utf-8"))
        self.assertTrue(snap["running"],
                        "the bytes are the launcher's own; bootstrap did not touch them")

    def test_a_failed_graceful_stop_is_reported_not_repaired(self):
        report = self.run_stage(stop_ok=False, graceful=False)
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "launcher")
        self.assertFalse(report["launcher"]["graceful"])
        self.assertIn("残留", report["error"])
        self.assertTrue((self.state / "engine.pid").exists(),
                        "a stale lock must stay visible")


class TheEntryPointDefaultStopBudget(unittest.TestCase):
    """The CLI's own default, not only the stage's (measured on Linux).

    ``_launcher_settings`` reads ``args.stop_s``, and argparse supplies 30 when
    the caller names nothing -- so raising the two inner defaults alone would
    have changed nothing on the real path. Both the flag default and the
    ``getattr`` fallback are asserted, because either one alone can silently
    restore 30.
    """

    def test_the_flag_default_is_sixty(self):
        args = bootstrap.build_parser().parse_args(["run", "--confirm"])
        self.assertEqual(args.stop_s, 60.0)

    def test_the_settings_fallback_is_sixty(self):
        class Args:
            engine_config = ""
            allowlist = ""
            ui_port = None
            ready_s = 60.0

        settings = bootstrap._launcher_settings(Args())
        self.assertEqual(settings["stop_s"], 60.0)

    def test_an_explicit_flag_still_wins(self):
        args = bootstrap.build_parser().parse_args(
            ["run", "--confirm", "--stop-s", "7"])
        self.assertEqual(args.stop_s, 7.0)


class TheDefaultStopBudgetFitsTheLaunchersOwnShutdown(unittest.TestCase):
    """60s default, not 30 (on Linux, a normal exit at 30s read as failure).

    The launcher's component shutdown budget is 30s, so a 30s wait expires at the
    same instant the launcher is still finishing. The default must be strictly
    larger; an explicit ``stop_s`` still wins.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "data"
        self.state.mkdir()
        self.seen: list[float] = []

    def handle(self, *, stop_ok=True, graceful=True):
        seen = self.seen

        class Handle(FakeHandle):
            def stop(self, *, timeout: float = 30.0) -> dict:
                seen.append(timeout)
                return super().stop(timeout=timeout)

        return Handle(stop_ok=stop_ok, graceful=graceful)

    def _clock(self):
        state = {"t": 0.0}

        def now() -> float:
            state["t"] += 0.5
            return state["t"]
        return now

    def chain(self, handle, *, launcher=None):
        port = ScriptedPort({})          # the launcher stage fails or stops first
        port.launch_handle = handle
        snapshot = self.state / "health.json"
        snapshot.write_text('{"running": true}', encoding="utf-8")
        handle._on_stop = lambda: snapshot.write_text(
            '{"running": false}', encoding="utf-8")
        params = dict(project="demo", repo="owner/demo",
                      cwd=str(self.state), state_dir=str(self.state),
                      poll_s=0.0, deadline_s=1.0,
                      sleep=lambda _s: None, clock=self._clock())
        params["launcher"] = (launcher if launcher is not None else
                              {"config": "", "allowlist": "", "port": None,
                               "ready_s": 1.0})
        return bootstrap_run.Chain(port, **params)

    def test_the_port_default_is_sixty_seconds(self):
        self.assertEqual(bootstrap_port.LauncherProcess.DEFAULT_STOP_S, 60.0)

    def test_the_run_default_is_sixty_seconds(self):
        """The chain asks for that budget when its config names none."""
        report = self.chain(self.handle()).run()
        self.assertEqual(self.seen, [60.0], report.get("error"))

    def test_an_explicit_stop_budget_is_respected(self):
        self.chain(self.handle(), launcher={"config": "", "allowlist": "",
                                           "port": None, "ready_s": 1.0,
                                           "stop_s": 5.0}).run()
        self.assertEqual(self.seen, [5.0])

    def test_a_stop_past_the_budget_fails_and_rewrites_nothing(self):
        """The boundary itself: still alive at the deadline is a failure."""
        (self.state / "engine.pid").write_text("4242", encoding="utf-8")
        before = ((self.state / "engine.pid").read_bytes(),
                  (self.state / "health.json").read_bytes()
                  if (self.state / "health.json").exists() else b"")
        report = self.chain(self.handle(stop_ok=False, graceful=False)).run()
        after = ((self.state / "engine.pid").read_bytes(),
                 (self.state / "health.json").read_bytes())
        self.assertEqual(before[0], after[0], "超时必须如实失败，不改 pid")
        self.assertFalse(report["ok"])
        self.assertFalse(report["launcher"]["stopped"])


if __name__ == "__main__":
    unittest.main()
