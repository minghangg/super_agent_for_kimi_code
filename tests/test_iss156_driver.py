"""#156 P1: the load-test driver must not hide a failing scenario.

QA cid 7258636036 filed this as P1 because ``run_once`` ended with ``return``
inside ``finally``: any exception the scenario raised was replaced by the stop
result, so "the load test passed" could not be trusted. The fix moves the
``return`` out; these are the cases that keep it out, because ruff would catch a
reintroduction only for people who run ruff, while a test catches it for the
next person who edits the file.

The subject is the driver itself, not the page leg, which is why it is a file:
``test_iss156_workbench_leg.py`` had reached 308 logic lines.
"""
from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import block, free_port

from super_agent import launcher, runner
from super_agent.launcher_parts import workbench_leg

SECTION = workbench_leg.SECTION


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "data"
        self.root.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def store(self):
        from super_agent.store import Store

        return Store(self.root)

    def build(self, port: int) -> runner.Runner:
        class Dummy:
            def run_once(self):
                return {"ok": True}

        cfg = {"engine": {"launcher_stop_budget_s": 2},
               "github": {"poll_interval_s": 3600},
               SECTION: {"port": port}}
        return launcher.build_runner(
            cfg, self.store(), engine=Dummy(), enable_wss=False,
            enable_decide_watch=False, enable_at=False, enable_reporter=False,
            enable_readapi=False, keep={})

    def run_once(self, rn: runner.Runner, *, until=None):
        """The production shape under test — same code as the leg test's driver."""

        async def scenario():
            await rn.start()
            try:
                if until is not None:
                    await asyncio.get_running_loop().run_in_executor(None, until)
            finally:
                stopped = await asyncio.wait_for(rn.stop(), timeout=10)
            return stopped

        return asyncio.run(scenario())


class TestRunOnceDoesNotSwallow(_Base):
    def test_a_failing_scenario_reaches_the_caller(self):
        rn = self.build(free_port())

        def boom():
            raise RuntimeError("压测里真炸了")

        with self.assertRaises(RuntimeError) as caught:
            self.run_once(rn, until=boom)
        self.assertIn("压测里真炸了", str(caught.exception),
                      "run_once 吞掉了压测的异常：判据 11 的证据链不成立")

    def test_the_leg_is_still_stopped_after_a_failing_scenario(self):
        """The ``finally`` still stops the runner: the fix is not a removal."""
        port = free_port()
        rn = self.build(port)

        def boom():
            raise RuntimeError("炸")

        with self.assertRaises(RuntimeError):
            self.run_once(rn, until=boom)
        self.assertFalse(rn.component(SECTION).health.running,
                         "异常路径也必须把页面腿停掉")
        probe = block(port)          # a leaked listener would fail this bind
        probe.close()


if __name__ == "__main__":
    unittest.main()
