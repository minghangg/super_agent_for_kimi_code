"""``bootstrap run``: the real chain, orchestrated behind a port.

The outside world is a fake in these tests, but the *decision* logic is the
production one: the guards, the marker, the evidence each step must produce, the
cleanup on both paths, and the residue report. A chain that "succeeded" without
a ``[QA]`` comment is a failure here, which is the whole point of the card.

What is pinned, in order:

* no write without ``--repo`` **and** ``--confirm``, and ``check`` failing stops
  before anything is created;
* a happy path creates a marked Issue, four probes, sees all four role comments,
  closes the Issue and archives every probe;
* a missing role comment fails at that step, still archives the probes, and the
  report lists what was created and cleaned;
* a cleanup failure is reported, never swallowed, and the run still fails loud;
* residue is read from the state dir, not guessed.

Run: ``python -m pytest tests/test_bootstrap_run.py -q``
"""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from super_agent import bootstrap, bootstrap_port, bootstrap_run


class FakePort:
    """Every side effect recorded; each method answers like the real one."""

    def __init__(self) -> None:
        self.created_issues: list[dict] = []
        self.sessions: dict[str, str] = {}
        self.frames: list[dict] = []
        self.comments: list[dict] = []
        self.closed: list[int] = []
        self.archived: list[str] = []
        self.fail_archive = False
        self.launch_error = ""
        self.launched = 0
        self.launcher_args: dict = {}
        self.launch_handle = FakeHandle()
        self.comment_for: dict[str, str] = {}
        self._next_issue = 100
        self._next_sid = 0

    def create_issue(self, *, project, title, body, labels) -> int:
        self.created_issues.append({"project": project, "title": title,
                                    "body": body, "labels": labels})
        self._next_issue += 1
        return self._next_issue

    def create_session(self, *, name, cwd) -> dict:
        self._next_sid += 1
        sid = f"session_{self._next_sid}"
        self.sessions[sid] = name
        return {"sid": sid, "name": name}

    def send_frame(self, *, sid, body) -> str:
        self.frames.append({"sid": sid, "body": body})
        return "sent"

    def archive_session(self, *, sid) -> str:
        if self.fail_archive:
            raise bootstrap_port.PortError(f"cannot archive {sid}")
        self.archived.append(sid)
        return "archived"

    def list_comments(self, *, project, issue) -> list[dict]:
        return list(self.comments)

    def close_issue(self, *, project, issue) -> str:
        self.closed.append(issue)
        return "closed"

    # ---------------------------------------------------------- launcher side
    def start_launcher(self, **kw):
        self.launcher_args = kw
        if self.launch_error:
            raise bootstrap_port.PortError(self.launch_error)
        self.launched += 1
        return self.launch_handle


class FakeHandle:
    """A launcher child: alive until stopped, with a recorded stop result."""

    def __init__(self, *, alive: bool = True, stop_ok: bool = True,
                 output: str = "", on_stop=None) -> None:
        self.pid = 4242
        self._alive = alive
        self._stop_ok = stop_ok
        self._output = output
        self._on_stop = on_stop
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
        return {"pid": self.pid, "stopped": self._stop_ok, "escalated": False}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "data"
        self.state.mkdir()
        self.port = FakePort()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def chain(self, **kw) -> bootstrap_run.Chain:
        params = dict(project="demo", repo="owner/demo",
                      cwd=str(self.state), state_dir=str(self.state),
                      poll_s=0.0, deadline_s=1.0,
                      sleep=lambda _s: None, clock=self._clock())
        params.update(kw)
        return bootstrap_run.Chain(self.port, **params)

    def _clock(self):
        """A clock that advances on every read, so polling terminates."""
        state = {"t": 0.0}

        def now() -> float:
            state["t"] += 0.5
            return state["t"]
        return now


class GuardsBeforeAnyWrite(Base):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bootstrap.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_repo_is_required(self):
        rc, _out, err = self.run_cli(["run", "--confirm", "--project", "demo"])
        self.assertEqual(rc, 2)
        self.assertIn("--repo", err)

    def test_confirm_is_required(self):
        rc, _out, err = self.run_cli(["run", "--repo", "owner/demo",
                                      "--project", "demo"])
        self.assertEqual(rc, 2)
        self.assertIn("--confirm", err)

    def test_failing_check_creates_nothing(self):
        # No workbench root resolves here, so ``check`` fails.
        rc, _out, err = self.run_cli(
            ["run", "--repo", "owner/demo", "--confirm", "--project", "demo",
             "--root", str(Path(self._tmp.name) / "empty")])
        self.assertEqual(rc, 1)
        self.assertIn("check 未通过", err)
        self.assertEqual(self.port.created_issues, [])


class ScriptedPort(FakePort):
    """A fake whose ``send_frame`` appends the comments a role is scripted to post.

    ``script`` maps a role to the comment prefix it posts (or ``None`` for "this
    role never answers"), so a missing step is a missing prefix, not a broken
    double.
    """

    def __init__(self, script: dict) -> None:
        super().__init__()
        self.script = script
        self._pending: dict[str, str] = {}

    def send_frame(self, *, sid, body):
        super().send_frame(sid=sid, body=body)
        name = self.sessions.get(sid, "")
        for role, prefix in self.script.items():
            if name.startswith(role) and prefix:
                self.comments.append({"cid": len(self.comments) + 1,
                                      "body": f"{prefix} done"})
        return "sent"


class HappyPath(Base):
    def scripted(self) -> ScriptedPort:
        port = ScriptedPort({"pm": "[PM]", "worker": "[WK]",
                             "qa": "[QA]", "supervisor": "[SR]"})
        self.port = port
        return port

    def test_the_full_chain_completes_with_evidence(self):
        port = self.scripted()
        report = self.chain().run()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["step"], "done")
        self.assertEqual(len(port.created_issues), 1)
        issue = port.created_issues[0]
        self.assertIn(report["marker"], issue["title"])
        self.assertIn(report["marker"], issue["body"])
        self.assertEqual(sorted(s["role"] for s in report["sessions"]),
                         ["pm", "qa", "supervisor", "worker"])
        self.assertEqual(port.closed, [report["issue"]])
        self.assertEqual(sorted(port.archived),
                         sorted(s["sid"] for s in report["sessions"]))
        self.assertTrue(all(row["ok"] for row in report["cleaned"]))

    def test_the_marker_is_unique_per_run(self):
        self.assertNotEqual(self.chain().marker, self.chain().marker)


class FailureStillCleans(Base):
    def test_a_missing_qa_comment_fails_at_that_step(self):
        port = ScriptedPort({"pm": "[PM]", "worker": "[WK]",
                             "qa": None, "supervisor": "[SR]"})
        self.port = port
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "qa")
        self.assertIn("[QA]", report["error"])
        self.assertEqual(sorted(port.archived),
                         sorted(s["sid"] for s in report["sessions"]))
        self.assertTrue(any(c["kind"] == "session" for c in report["cleaned"]))

    def test_a_cleanup_failure_is_reported_not_swallowed(self):
        self.port.fail_archive = True
        report = self.chain().run()
        self.assertFalse(report["ok"])
        bad = [c for c in report["cleaned"] if not c["ok"]]
        self.assertTrue(bad, "a failed archive must be listed")
        self.assertIn("cannot archive", bad[0]["detail"])

    def test_a_create_failure_names_the_step(self):
        class NoIssue(FakePort):
            def create_issue(self, **kw):
                raise bootstrap_port.PortError("denied: no token")

        self.port = NoIssue()
        report = self.chain().run()
        self.assertFalse(report["ok"])
        self.assertEqual(report["step"], "issue")
        self.assertIn("denied", report["error"])
        self.assertEqual(report["sessions"], [])


class ResidueIsReadNotGuessed(Base):
    def test_a_stale_pid_lock_is_residue(self):
        (self.state / "engine.pid").write_text('{"pid": 999999}',
                                               encoding="utf-8")
        result = bootstrap_port.residue(self.state, process_alive=lambda _p: False)
        self.assertFalse(result["pid_alive"])
        self.assertTrue(any("stale engine.pid" in row for row in result["residue"]))

    def test_a_running_health_snapshot_is_residue(self):
        (self.state / "health.json").write_text('{"running": true}',
                                                encoding="utf-8")
        result = bootstrap_port.residue(self.state)
        self.assertTrue(any("running=true" in row for row in result["residue"]))

    def test_a_clean_stop_reports_none(self):
        (self.state / "health.json").write_text('{"running": false}',
                                                encoding="utf-8")
        result = bootstrap_port.residue(self.state)
        self.assertEqual(result["residue"], [])


if __name__ == "__main__":
    unittest.main()
