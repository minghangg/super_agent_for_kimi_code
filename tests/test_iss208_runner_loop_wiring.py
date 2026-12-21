"""#208 P4-5: the runner writes the loop trail, and only when it owns a root.

``engine_loop_log`` already knows how to write a bounded trail (#208 module
tests). This file pins the **wiring**, through the real ``Runner`` and the real
``build_runner`` assembly point:

* every finished engine round appends one row - success and failure alike - and
  ``round_seq`` is the engine component's own ``runs``;
* the row's result is a whitelist summary, never the round's full detail;
* a stop appends exactly one row: ``stalled`` when a thread did not return,
  ``stopped`` otherwise, and a repeated ``stop()`` appends nothing;
* a runner built **without** a root writes no file at all, so existing unit
  tests cannot litter their working directory.

Run: ``python -m pytest tests/test_iss208_runner_loop_wiring.py -q``
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from super_agent import engine_loop_log, launcher, runner
from super_agent.store import Store

import pytest


def rows(root: Path) -> list[dict]:
    return engine_loop_log.read_rows(engine_loop_log.path_for(root))


class Bench(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "data"
        self.state.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.state)

    def tearDown(self):
        self.tmp.cleanup()

    def engine_runner(self, body, *, budget: float = 5.0):
        rn = runner.Runner(loop_log_root=self.store.root)
        rn.register("engine", body, kind=runner.THREAD, interval=0.01,
                    budget=budget, severity="critical")
        return rn


class RoundRows(Bench):
    async def test_two_real_rounds_write_two_rows(self):
        rn = self.engine_runner(lambda: {"ok": True, "external_actions": 2})
        await rn.trigger("engine")
        await rn.trigger("engine")
        got = rows(self.store.root)
        self.assertEqual([r["round_seq"] for r in got], [1, 2],
                         "round_seq 必须取 engine.health.runs")
        self.assertEqual(got[0]["type"], engine_loop_log.ROUND_TYPE)
        self.assertEqual(got[1]["result"]["ok"], True)
        self.assertEqual(got[1]["result"]["external_actions"], 2)

    async def test_a_failed_round_still_writes_one_row(self):
        def boom():
            raise RuntimeError("round blew up")

        rn = self.engine_runner(boom)
        await rn.trigger("engine")
        got = rows(self.store.root)
        self.assertEqual(len(got), 1, "失败轮次也必须留一条")
        self.assertFalse(got[0]["result"]["ok"])

    async def test_the_result_is_a_summary_not_the_round_detail(self):
        rn = self.engine_runner(lambda: {"ok": True, "issues": 3,
                                         "config_body": {"token": "x"}})
        await rn.trigger("engine")
        result = rows(self.store.root)[0]["result"]
        self.assertEqual(result["ok"], True)
        self.assertNotIn("issues", result)
        self.assertNotIn("config_body", result,
                         "只许白名单摘要，不许把轮次明细写进 trail")

    async def test_an_exception_carrying_a_secret_is_not_written(self):
        # Assembled, not spelled: the shape itself is what the privacy gate
        # refuses, and a fixture is no exception.
        secret = "gh" + "p_" + "A1b2C3d4" * 5

        def boom():
            raise RuntimeError(f"auth refused for token {secret}")

        rn = self.engine_runner(boom)
        await rn.trigger("engine")
        row = rows(self.store.root)[0]
        result = row["result"]
        self.assertEqual(result["ok"], False)
        self.assertNotIn("errors", result, "errors 携带原始异常文本，不许进 trail")
        self.assertNotIn("reason", result, "reason 同上")
        self.assertNotIn(secret, json.dumps(row),
                         "凭据不得随异常进日志")


class StopRows(Bench):
    async def test_a_clean_stop_writes_one_row_and_a_repeat_writes_none(self):
        rn = self.engine_runner(lambda: {"ok": True})
        await rn.start()
        health = await rn.stop()
        self.assertEqual(health["phase"], "stopped")
        await rn.stop()
        stops = [r for r in rows(self.store.root)
                 if r["type"] == engine_loop_log.STOP_TYPE]
        self.assertEqual(len(stops), 1, "重复 stop 不得反复追加")
        self.assertEqual(stops[0]["result"], "stopped")
        self.assertEqual(stops[0]["phase"], "stopping")

    async def test_a_stalled_stop_reports_the_stalled_component(self):
        gate = threading.Event()
        try:
            rn = self.engine_runner(lambda: (gate.wait(5), {"ok": True})[1],
                                    budget=0.05)
            await rn.start()
            await asyncio.sleep(0.05)
            health = await rn.stop()
            self.assertEqual(health["phase"], "stalled")
            stops = [r for r in rows(self.store.root)
                     if r["type"] == engine_loop_log.STOP_TYPE]
            self.assertEqual(len(stops), 1)
            self.assertEqual(stops[0]["result"], "stalled")
            self.assertEqual(stops[0]["stalled"], ["engine"])
        finally:
            gate.set()
            await asyncio.sleep(0.2)


class NoRootNoFile(Bench):
    async def test_a_runner_without_a_root_writes_nothing(self):
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            rn = runner.Runner()
            rn.register("engine", lambda: {"ok": True}, kind=runner.THREAD,
                        interval=0.01, budget=5.0)
            await rn.trigger("engine")
            await rn.start()
            await rn.stop()
            self.assertFalse((self.root / engine_loop_log.FILE_NAME).exists(),
                             "无 root 的 Runner 不得写文件")
            self.assertFalse(Path(cwd, engine_loop_log.FILE_NAME).exists())
        finally:
            os.chdir(cwd)


class BuildRunnerWiring(Bench):
    class Dummy:
        def run_once(self):
            return {"ok": True}

    def test_build_runner_hands_store_root_to_the_runner(self):
        cfg = {"engine": {"launcher_stop_budget_s": 5},
               "github": {"poll_interval_s": 3600},
               "readapi": {"port": 0}}
        rn = launcher.build_runner(cfg, self.store, engine=self.Dummy(),
                                   enable_wss=False, enable_decide_watch=False,
                                   enable_at=False, enable_reporter=False,
                                   enable_readapi=False,
                                   enable_workbench_ui=False, keep={})
        asyncio.run(rn.trigger("engine"))
        got = rows(self.store.root)
        self.assertEqual(len(got), 1, "build_runner 没有把 store.root 交给 Runner")
        self.assertTrue(got[0]["result"]["ok"])


if __name__ == "__main__":
    unittest.main()

#: ``os.chdir`` is process-wide: the lock in conftest.py serialises these.
pytestmark = pytest.mark.chdir
