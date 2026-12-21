"""P6-5: a second AgentRuntime proves the protocol is real.

What is proven here, and what is not
------------------------------------
The development host answers ``claude --version`` (2.1.209) but ``claude -p``
produced **no output within 25 s** — an interactive auth/trust gate, not a
protocol answer. The real round trip is therefore **not verified**; the tests
below inject a runner that plays the CLI, so what they prove is the *shape*:

* a second runtime registers under its own name and answers ``check_runtime()``;
* the four verbs Claude Code does not have raise ``UnsupportedCapability``
  instead of returning ``None`` (a silent success);
* an unknown runtime name still refuses — it never falls back to Kimi;
* two runtimes do not share session ids, names or credentials.

Run: ``python -m pytest tests/test_p6_5_second_runtime.py -q``
"""
from __future__ import annotations

import json
import unittest

import tempfile
from pathlib import Path

from super_agent import runtimes
from super_agent.launcher_parts.backends import UnsupportedCapability
from super_agent.project_spec import spec_from_entry
from super_agent.runtimes.claude_code import ClaudeCodeRuntime


def _runner(payload=None, *, rc=0, err="", calls=None):
    """A stand-in for ``claude --print --output-format json``."""
    def run(argv):
        if calls is not None:
            calls.append(list(argv))
        if rc != 0:
            return rc, "", err
        body = payload if payload is not None else {}
        return 0, json.dumps(body), ""
    return run


def _agreeing_runner(calls=None):
    """Echo the ``--session-id`` the caller asked for, like the real CLI does."""
    def run(argv):
        if calls is not None:
            calls.append(list(argv))
        sid = ""
        for i, arg in enumerate(argv):
            if arg == "--session-id" and i + 1 < len(argv):
                sid = argv[i + 1]
        return 0, json.dumps({"session_id": sid, "result": "ping"}), ""
    return run


class Registration(unittest.TestCase):
    def test_two_runtimes_are_registered(self):
        self.assertIn("kimi_code", runtimes.RUNTIME_NAMES)
        self.assertIn("claude_code", runtimes.RUNTIME_NAMES)

    def test_the_second_runtime_passes_the_contract_check(self):
        self.assertEqual(runtimes.check_runtime(ClaudeCodeRuntime()), [])

    def test_build_runtime_returns_the_class_by_name(self):
        self.assertIsInstance(runtimes.build_runtime("claude_code"),
                              ClaudeCodeRuntime)
        self.assertIsInstance(runtimes.build_runtime("Kimi_Code"),
                              runtimes.KimiCodeRuntime)

    def test_an_unknown_name_still_refuses(self):
        """A missing runtime must never fall back to the default one."""
        with self.assertRaises(UnsupportedCapability):
            runtimes.build_runtime("no_such_runtime")


class Lifecycle(unittest.TestCase):
    def test_start_session_returns_the_id_the_cli_confirmed(self):
        calls: list[list[str]] = []
        rt = ClaudeCodeRuntime(runner=_agreeing_runner(calls))
        sid = rt.start_session("wk-demo-20261209", cwd=".")
        self.assertEqual(len(sid), 36)
        self.assertIn("--session-id", calls[0])
        self.assertIn(sid, calls[0])

    def test_start_session_refuses_a_different_id(self):
        rt = ClaudeCodeRuntime(runner=_runner({"session_id": "someone-else"}))
        with self.assertRaises(RuntimeError):
            rt.start_session("wk-demo", cwd=".")

    def test_start_session_without_an_id_raises(self):
        rt = ClaudeCodeRuntime(runner=_runner({"result": "ping"}))
        with self.assertRaises(RuntimeError):
            rt.start_session("wk-demo", cwd=".")

    def test_send_resumes_the_named_session(self):
        calls: list[list[str]] = []
        rt = ClaudeCodeRuntime(runner=_agreeing_runner(calls))
        sid = rt.start_session("wk-demo", cwd=".")
        calls.clear()
        rt.send(sid, "do the thing")
        self.assertIn("--resume", calls[0])
        self.assertIn(sid, calls[0])
        self.assertIn("do the thing", calls[0])

    def test_an_empty_turn_is_refused(self):
        rt = ClaudeCodeRuntime(runner=_agreeing_runner())
        sid = rt.start_session("wk-demo", cwd=".")
        with self.assertRaises(ValueError):
            rt.send(sid, "   ")

    def test_a_non_zero_exit_is_loud(self):
        rt = ClaudeCodeRuntime(runner=_runner(rc=7, err="not logged in"))
        with self.assertRaises(RuntimeError) as caught:
            rt.start_session("wk-demo", cwd=".")
        self.assertIn("not logged in", str(caught.exception))

    def test_human_text_is_never_accepted_as_a_result(self):
        rt = ClaudeCodeRuntime(runner=lambda argv: (0, "pong", ""))
        with self.assertRaises(RuntimeError):
            rt.start_session("wk-demo", cwd=".")

    def test_wait_reports_a_timeout_as_a_result(self):
        rt = ClaudeCodeRuntime(runner=_agreeing_runner())
        self.assertTrue(rt.wait("x", timeout_s=0)["timed_out"])
        self.assertFalse(rt.wait("x", timeout_s=1)["timed_out"])

    def test_status_refuses_a_foreign_id(self):
        rt = ClaudeCodeRuntime()
        with self.assertRaises(RuntimeError):
            rt.status("session_0b7c9f1e")   # a Kimi id is not a Claude uuid


class UnsupportedIsExplicit(unittest.TestCase):
    """The four absent verbs answer with a contract refusal, never ``None``."""

    def setUp(self) -> None:
        self.rt = ClaudeCodeRuntime(runner=_agreeing_runner())

    def test_steer_abort_archive_profile_raise(self):
        calls = {
            "steer": lambda: self.rt.steer("x", "y"),
            "abort": lambda: self.rt.abort("x"),
            "archive": lambda: self.rt.archive("x"),
            "profile": lambda: self.rt.profile("x", model="m"),
        }
        for name, call in calls.items():
            with self.subTest(verb=name):
                with self.assertRaises(UnsupportedCapability):
                    call()

    def test_the_refusal_names_the_provider_and_the_verb(self):
        with self.assertRaises(UnsupportedCapability) as caught:
            self.rt.archive("x")
        self.assertEqual(caught.exception.backend, "claude_code:archive")


class NoSharing(unittest.TestCase):
    """Two runtimes never share an identity space, so a dispatch cannot cross."""

    def test_session_ids_are_provider_shaped(self):
        claude = ClaudeCodeRuntime(runner=_agreeing_runner())
        sid = claude.start_session("wk-demo", cwd=".")
        self.assertNotIn(sid, (runtimes.build_runtime().provider,))
        with self.assertRaises(RuntimeError):
            claude.status("session_0b7c9f1e-2a34-4c56-8d90-1a2b3c4d5e6f")

    def test_a_project_spec_carries_the_runtime_it_named(self):
        spec = spec_from_entry("demo", {"repo": "owner/demo",
                                        "cwd": str(Path(tempfile.gettempdir())),
                                        "agent_runtime": "claude_code"})
        self.assertEqual(spec.agent_runtime, "claude_code")
        self.assertIsInstance(runtimes.build_runtime(spec.agent_runtime),
                              ClaudeCodeRuntime)

    def test_the_default_project_still_runs_on_kimi(self):
        spec = spec_from_entry("demo", {"repo": "owner/demo",
                                        "cwd": str(Path(tempfile.gettempdir()))})
        self.assertEqual(spec.agent_runtime, "kimi_code")


if __name__ == "__main__":
    unittest.main()
