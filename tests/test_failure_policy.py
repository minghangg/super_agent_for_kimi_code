"""P4-1: one failure policy for ``cli run`` and the launcher.

Four acceptance cases, each pinned at the level that decides it:

* three ordinary exceptions stop ``cli run`` with ``reason=max_failures``;
* a ``source_fatal`` stops on the first round with ``reason=fatal``;
* a success after the second failure resets the counter to zero;
* a page port conflict keeps the engine running but makes the aggregate
  ``ready`` false - and a critical service failure still stops the host.

The policy itself is tested directly too, because that is where the two entries
would drift if someone edited one number.

Run: ``python -m pytest tests/test_failure_policy.py -q``
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

from super_agent import failure_policy, runloop
from super_agent.launcher_parts import readapi
from super_agent.runner import Runner
from super_agent.runner_parts.components import Component
from super_agent.store import Store


class Policy(unittest.TestCase):
    def test_defaults_are_three_and_six_hundred(self):
        policy = failure_policy.Policy()
        self.assertEqual(policy.max_failures, 3)
        self.assertEqual(policy.budget_s, 600.0)

    def test_three_consecutive_failures_exhaust(self):
        streak = failure_policy.Streak(failure_policy.Policy())
        verdict = failure_policy.Verdict(failed=True, error="boom")
        for n in (1, 2):
            out = streak.record(verdict, 1.0)
            self.assertFalse(out.exhausted, n)
        out = streak.record(verdict, 2.0)
        self.assertTrue(out.exhausted)
        self.assertEqual(out.reason, failure_policy.MAX_FAILURES)

    def test_a_fatal_fault_exhausts_immediately(self):
        streak = failure_policy.Streak(failure_policy.Policy())
        out = streak.record(failure_policy.Verdict(failed=True, fatal=True), 1.0)
        self.assertTrue(out.exhausted)
        self.assertEqual(out.reason, failure_policy.FATAL)

    def test_a_success_resets_the_counter(self):
        streak = failure_policy.Streak(failure_policy.Policy())
        fail = failure_policy.Verdict(failed=True, error="x")
        streak.record(fail, 1.0)
        streak.record(fail, 2.0)
        self.assertEqual(streak.consecutive, 2)
        streak.record(failure_policy.Verdict(), 3.0)
        self.assertEqual(streak.consecutive, 0)

    def test_the_time_budget_stops_before_the_count(self):
        streak = failure_policy.Streak(
            failure_policy.Policy(max_failures=10, budget_s=5.0))
        fail = failure_policy.Verdict(failed=True, error="x")
        streak.record(fail, 0.0)
        out = streak.record(fail, 6.0)
        self.assertTrue(out.exhausted)
        self.assertEqual(streak.consecutive, 2)

    def test_an_optional_failure_is_not_counted(self):
        streak = failure_policy.Streak(failure_policy.Policy(max_failures=1))
        verdict = failure_policy.Verdict(failed=True, severity=failure_policy.OPTIONAL,
                                         error="page down")
        out = streak.record(verdict, 1.0)
        self.assertFalse(out.exhausted)
        self.assertTrue(failure_policy.optional_failure(verdict))


class Classify(unittest.TestCase):
    def test_a_raise_is_a_failure(self):
        verdict = failure_policy.classify(None, error=RuntimeError("boom"))
        self.assertTrue(verdict.failed)
        self.assertIn("boom", verdict.error)

    def test_errors_in_a_returned_summary_count(self):
        verdict = failure_policy.classify({"errors": ["bad cursor"]})
        self.assertTrue(verdict.failed)
        self.assertIn("bad cursor", verdict.error)

    def test_source_fatal_is_fatal_even_when_returned(self):
        verdict = failure_policy.classify({"source_fatal": True, "errors": ["401"]})
        self.assertTrue(verdict.failed and verdict.fatal)

    def test_a_clean_summary_is_clean(self):
        self.assertFalse(failure_policy.classify({"errors": []}).failed)

    def test_optional_severity_is_kept(self):
        verdict = failure_policy.classify({"errors": ["x"]}, severity="optional")
        self.assertEqual(verdict.severity, failure_policy.OPTIONAL)


class _Store(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state")

    def tearDown(self):
        self._tmp.cleanup()


class RunLoop(_Store):
    """The ``cli run`` path, driven through ``runloop.run_loop``."""

    def test_three_ordinary_exceptions_stop_with_max_failures(self):
        class Boom:
            def __init__(self):
                self.calls = 0

            def run_once(self):
                self.calls += 1
                raise RuntimeError(f"boom {self.calls}")

            def write_health(self, **_kw):
                pass

        engine = Boom()
        out = runloop.run_loop(engine, self.store, interval=0, max_failures=3,
                               sleep=lambda _s: None)
        self.assertEqual(out["reason"], "max_failures")
        self.assertEqual(out["exit_code"], 1)
        self.assertEqual(engine.calls, 3)
        self.assertEqual(out["consecutive_failures"], 3)

    def test_source_fatal_stops_on_the_first_round(self):
        class Fatal:
            calls = 0

            def run_once(self):
                Fatal.calls += 1
                return {"source_fatal": True, "errors": ["401 unauthorized"]}

            def write_health(self, **_kw):
                pass

        out = runloop.run_loop(Fatal(), self.store, interval=0,
                               sleep=lambda _s: None)
        self.assertEqual(out["reason"], "fatal")
        self.assertEqual(out["exit_code"], 1)
        self.assertEqual(Fatal.calls, 1, "a fatal must not be retried")

    def test_a_success_after_the_second_failure_resets_the_counter(self):
        class Flaky:
            def __init__(self):
                self.calls = 0

            def run_once(self):
                self.calls += 1
                if self.calls in (1, 2):
                    raise RuntimeError("transient")
                return {"errors": []}

            def write_health(self, **_kw):
                pass

        engine = Flaky()
        out = runloop.run_loop(engine, self.store, interval=0, max_failures=3,
                               max_rounds=4, sleep=lambda _s: None)
        self.assertEqual(out["reason"], "max_rounds")
        self.assertEqual(out["exit_code"], 0)
        self.assertEqual(out["consecutive_failures"], 0)

    def test_a_returned_error_summary_is_not_a_clean_round(self):
        class Swallowed:
            calls = 0

            def run_once(self):
                Swallowed.calls += 1
                return {"errors": ["cursor unreadable"]}

            def write_health(self, **_kw):
                pass

        out = runloop.run_loop(Swallowed(), self.store, interval=0,
                               max_failures=2, sleep=lambda _s: None)
        self.assertEqual(out["reason"], "max_failures")
        self.assertEqual(Swallowed.calls, 2)


class ComponentKeepsSummary(unittest.TestCase):
    def test_the_body_summary_is_kept_not_dropped(self):
        comp = Component("engine", lambda: {"errors": [], "issues": 4, "mode": "observe"})
        out = asyncio.run(comp.run_once())
        self.assertEqual(out["issues"], 4, "the body's summary must survive")
        self.assertEqual(out["mode"], "observe")
        self.assertTrue(out["ok"])

    def test_a_returned_error_summary_marks_the_run_failed(self):
        comp = Component("engine", lambda: {"errors": ["bad"], "source_fatal": True})
        out = asyncio.run(comp.run_once())
        self.assertFalse(out["ok"])
        self.assertTrue(out["fatal"])
        self.assertIn("bad", comp.health.last_error)

    def test_severity_is_published(self):
        comp = Component("page", lambda: None, severity="optional")
        self.assertEqual(comp.health.as_dict()["severity"], "optional")


class RunnerBudget(unittest.TestCase):
    """A critical component that keeps failing stops the host; optional does not."""

    def _runner(self, body, *, severity):
        rn = Runner()
        rn.register("leg", body, interval=0, severity=severity)
        return rn

    def test_three_critical_failures_set_the_stop_reason(self):
        async def go():
            rn = self._runner(lambda: (_ for _ in ()).throw(RuntimeError("x")),
                              severity="critical")
            for _ in range(3):
                await rn.trigger("leg")
            return rn
        rn = asyncio.run(go())
        self.assertEqual(rn.stop_reason, failure_policy.MAX_FAILURES)
        self.assertTrue(rn._stop.is_set())
        self.assertIn("x", rn.stop_error)

    def test_a_success_resets_the_runner_streak(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] in (1, 2):
                raise RuntimeError("blip")
            return {}

        async def go():
            rn = self._runner(flaky, severity="critical")
            for _ in range(4):
                await rn.trigger("leg")
            return rn
        rn = asyncio.run(go())
        self.assertEqual(rn.stop_reason, "")
        self.assertFalse(rn._stop.is_set())

    def test_an_optional_failure_never_stops_the_host(self):
        async def go():
            rn = self._runner(lambda: (_ for _ in ()).throw(RuntimeError("port held")),
                              severity="optional")
            for _ in range(5):
                await rn.trigger("leg")
            return rn
        rn = asyncio.run(go())
        self.assertEqual(rn.stop_reason, "")
        self.assertFalse(rn._stop.is_set())
        self.assertIn("port held", rn.component("leg").health.last_error)


class ReadyReflectsOptionalFailure(unittest.TestCase):
    """A held page port leaves the engine running but ``ready=false``."""

    def test_a_failed_optional_leg_makes_ready_false(self):
        snapshot = {"pid": os.getpid(), "running": True, "phase": "running",
                    "stalled": [],
                    "last_loop_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                  time.gmtime()),
                    "components": {
                        "engine": {"enabled": True, "running": True,
                                   "kind": "thread", "severity": "critical"},
                        "workbench_ui": {"enabled": True, "running": False,
                                         "kind": "service", "severity": "optional",
                                         "started": True,
                                         "last_error": "端口 58733 被占用"},
                    }}
        payload = readapi.health_payload(snapshot)
        self.assertTrue(payload["running"], "the engine must still be running")
        self.assertFalse(payload["ready"])
        self.assertEqual([f["component"] for f in payload["failures"]],
                         ["workbench_ui"])

    def test_an_optional_leg_off_by_config_is_not_a_failure(self):
        snapshot = {"pid": os.getpid(), "running": True, "phase": "running",
                    "stalled": [],
                    "last_loop_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                  time.gmtime()),
                    "components": {
                        "engine": {"enabled": True, "running": True,
                                   "kind": "thread", "severity": "critical"},
                        "workbench_ui": {"enabled": False, "running": False,
                                         "kind": "service", "severity": "optional",
                                         "last_error": "disabled"},
                    }}
        payload = readapi.health_payload(snapshot)
        self.assertTrue(payload["ready"])


if __name__ == "__main__":
    unittest.main()
