"""#208 P4-5: the runner captures a stalled engine round, once per run.

``engine_loop_log.stall`` already knows how to write the row and the stack (its
own tests). This file pins the **watchdog wiring** through the real ``Runner``:

* a run that outlives ``interval * 3`` writes one stall row, one stack file, a
  ``stalled`` engine row and a ``write_health(error=..., degraded=True)`` call;
* the same run is captured **once**, however many polls it survives;
* a normal short round and a deliberate stop write **no** stall row;
* a run that finally returns clears ``stalled`` again - success or failure - and
  a failure keeps its own ``last_error`` instead of the stale stall text;
* the watchdog exists only when the host owns a loop trail and registered an
  engine - a bare runner must not spawn it;
* a trail that cannot be written is a stderr warning, not a dead loop.

The tests use only the public surface: the clock is injected through
``Runner(clock=...)``, the round source is held by the test itself, and a poll is
driven by the real watchdog task instead of a private method. No test sleeps for
the threshold; a poll arrives within ``interval`` (0.05 s minimum), which is a
short wait and not a threshold wait.

Run: ``python -m pytest tests/test_iss208_runner_stall_watchdog.py -q``
"""
from __future__ import annotations

import asyncio
import io
import threading
import unittest
from unittest import mock

from super_agent import engine_loop_log, runner
from tests.test_iss208_runner_loop_wiring import Bench, rows

#: How long a test waits for one real watchdog poll to land. The watchdog's
#: poll interval is clamped to at least 0.05 s, so this is two polls plus
#: margin - a wait for the event, not for the stall threshold.
POLL_WAIT = 0.12


class _Clock:
    """A test-owned monotonic clock the runner and the test both read."""

    def __init__(self, value: float = 0.0) -> None:
        self.value = float(value)

    def __call__(self) -> float:
        return self.value


def _blocked_engine(case, *, interval: float = 0.01, budget: float = 5.0):
    """An engine body that blocks until the test releases it.

    The clock and the round source are owned by the test, not read back from the
    runner: the test needs to move one and count the other, and neither is part
    of the runner's public contract.
    """
    gate = threading.Event()
    started = threading.Event()

    def body():
        started.set()
        gate.wait(5.0)
        return {"ok": True}

    spy = _HealthSpy()
    clock = _Clock()
    rn = runner.Runner(round_source=spy, loop_log_root=case.store.root,
                       clock=clock)
    rn.register("engine", body, kind=runner.THREAD, interval=interval,
                budget=budget, severity="critical")
    return rn, spy, clock, gate, started


class StallRows(Bench):
    def blocked_engine(self, *, interval: float = 0.01, budget: float = 5.0):
        return _blocked_engine(self, interval=interval, budget=budget)

    async def test_a_run_past_the_threshold_writes_one_stall(self):
        rn, spy, clock, gate, started = self.blocked_engine()
        try:
            await rn.start()
            await asyncio.to_thread(started.wait, 2.0)
            comp = rn.component("engine")
            # The threshold is interval*3 = 0.03s; report 10s elapsed.
            clock.value = comp.run_started_mono + 10.0
            await asyncio.sleep(POLL_WAIT)
            stalls = [r for r in rows(self.store.root)
                      if r["type"] == engine_loop_log.STALL_TYPE]
            self.assertEqual(len(stalls), 1, "超过阈值必须有一条 stall 行")
            self.assertEqual(stalls[0]["round_seq"], 1)
            self.assertEqual(stalls[0]["stalled"], ["engine"])
            self.assertIn("interval*3", stalls[0]["reason"])
            stack = self.store.root / stalls[0]["stack_file"]
            self.assertTrue(stack.is_file(), "必须落一个独立栈文件")
            text = stack.read_text(encoding="utf-8")
            self.assertIn("test_iss208_runner_stall_watchdog.py", text,
                          "栈文件必须抓到被卡住的那条线程")
            self.assertIn("name=", text, "每条线程要带名字")
            self.assertTrue(comp.health.stalled)
            self.assertIn("engine round 1", comp.health.last_error)
            self.assertIn("engine", rn.health()["stalled"])
            self.assertEqual(len(spy.calls), 1, "health 必须被写一次")
            self.assertIn("engine round 1", spy.calls[0]["error"])
            self.assertTrue(spy.calls[0]["degraded"])
        finally:
            gate.set()
            await asyncio.sleep(0.05)

    async def test_the_same_run_is_captured_only_once(self):
        rn, spy, clock, gate, started = self.blocked_engine()
        try:
            await rn.start()
            await asyncio.to_thread(started.wait, 2.0)
            comp = rn.component("engine")
            clock.value = comp.run_started_mono + 10.0
            # Several real polls over the same run: still one capture.
            for _ in range(5):
                await asyncio.sleep(POLL_WAIT)
            stalls = [r for r in rows(self.store.root)
                      if r["type"] == engine_loop_log.STALL_TYPE]
            self.assertEqual(len(stalls), 1, "同一个 run 只许抓一次")
            self.assertEqual(len(list(self.store.root.glob("engine_stall_*.txt"))), 1)
            self.assertEqual(len(spy.calls), 1, "health 也只许写一次")
        finally:
            gate.set()
            await asyncio.sleep(0.05)

    async def test_a_short_round_writes_no_stall(self):
        spy = _HealthSpy()
        rn = runner.Runner(round_source=spy, loop_log_root=self.store.root,
                           clock=_Clock())
        rn.register("engine", lambda: {"ok": True}, kind=runner.THREAD,
                    interval=0.01, budget=5.0, severity="critical")
        await rn.start()
        await rn.trigger("engine")
        await asyncio.sleep(POLL_WAIT)
        kinds = [r["type"] for r in rows(self.store.root)]
        self.assertNotIn(engine_loop_log.STALL_TYPE, kinds)
        self.assertEqual(list(self.store.root.glob("engine_stall_*.txt")), [])
        self.assertFalse(rn.component("engine").health.stalled)
        self.assertEqual(spy.calls, [])
        await rn.stop()

    async def test_a_deliberate_stop_writes_no_stall(self):
        rn, spy, clock, gate, started = self.blocked_engine(budget=0.05)
        try:
            await rn.start()
            await asyncio.to_thread(started.wait, 2.0)
            # Past the threshold, but the operator stops before any poll sees it
            # as a stall: a stop must never be reported as one.
            comp = rn.component("engine")
            clock.value = comp.run_started_mono + 10.0
            health = await rn.stop()
            kinds = [r["type"] for r in rows(self.store.root)]
            self.assertNotIn(engine_loop_log.STALL_TYPE, kinds)
            self.assertEqual(list(self.store.root.glob("engine_stall_*.txt")), [])
            self.assertEqual(spy.calls, [], "停下来的宿主不写 stall health")
            self.assertEqual(health["phase"], "stalled",
                             "stop 预算内的线程仍是 stalled，但那是 stop 行")
            stop = next(r for r in rows(self.store.root)
                        if r["type"] == engine_loop_log.STOP_TYPE)
            self.assertEqual(stop["result"], "stalled")
        finally:
            gate.set()
            await asyncio.sleep(0.2)

    async def test_a_recovered_run_clears_the_stall(self):
        rn, spy, clock, gate, started = self.blocked_engine()
        await rn.start()
        try:
            await asyncio.to_thread(started.wait, 2.0)
            comp = rn.component("engine")
            clock.value = comp.run_started_mono + 10.0
            await asyncio.sleep(POLL_WAIT)
            self.assertTrue(comp.health.stalled)
        finally:
            gate.set()
        # Let the blocked thread return; the run is then finished and the next
        # round succeeds, which is the moment the stall is over.
        for _ in range(50):
            await asyncio.sleep(0.02)
            if not comp.health.running:
                break
        await rn.trigger("engine")
        self.assertFalse(comp.health.stalled, "轮次成功后必须清 stalled")
        self.assertEqual(comp.health.last_error, "")
        self.assertNotIn("engine", rn.health()["stalled"])
        await rn.stop()

    async def test_a_stalled_run_that_fails_keeps_its_own_error(self):
        gate = threading.Event()
        hold = threading.Event()
        started = threading.Event()

        def body():
            if not started.is_set():
                started.set()
                gate.wait(5.0)
                return {"ok": False, "errors": ["round blew up"]}
            # Later rounds block too, so the loop cannot overwrite the failed
            # round's ``last_error`` with a success before the test reads it.
            hold.wait(5.0)
            return {"ok": True}

        spy = _HealthSpy()
        clock = _Clock()
        rn = runner.Runner(round_source=spy, loop_log_root=self.store.root,
                           clock=clock)
        rn.register("engine", body, kind=runner.THREAD, interval=0.01,
                    budget=5.0, severity="critical")
        await rn.start()
        try:
            await asyncio.to_thread(started.wait, 2.0)
            comp = rn.component("engine")
            # The limit is interval*3; report 1000s elapsed, far past it.
            clock.value = comp.run_started_mono + 1000.0
            await asyncio.sleep(POLL_WAIT)
            self.assertTrue(comp.health.stalled)
            self.assertIn("engine round 1", comp.health.last_error)
        finally:
            gate.set()
        # The blocked run returns **failed**: the thread is back, so the stall is
        # over, but the failure it reported must survive as ``last_error``.
        for _ in range(100):
            await asyncio.sleep(0.02)
            if not comp.health.stalled:
                break
        self.assertFalse(comp.health.stalled, "轮次结束（失败也算）就不再是 stalled")
        self.assertNotIn("engine", rn.health()["stalled"],
                         "Runner 聚合也必须清掉")
        self.assertIn("round blew up", comp.health.last_error,
                      "失败自身的原因必须保留")
        self.assertNotIn("engine round 1", comp.health.last_error,
                         "过期的 stall 文本不许顶替失败原因")
        hold.set()
        await rn.stop()

    async def test_stalled_then_stopped_appends_the_final_row(self):
        rn, spy, clock, gate, started = self.blocked_engine(budget=0.05)
        await rn.start()
        try:
            await asyncio.to_thread(started.wait, 2.0)
            first = await rn.stop()
            self.assertEqual(first["phase"], "stalled")
            again = await rn.stop()
            self.assertEqual(again["phase"], "stalled", "线程仍在跑，还是 stalled")
            stops = [r for r in rows(self.store.root)
                     if r["type"] == engine_loop_log.STOP_TYPE]
            self.assertEqual(len(stops), 1, "重复相同 stalled 不得追加")
            self.assertEqual(stops[0]["result"], "stalled")
        finally:
            gate.set()
        final = await rn.stop()
        self.assertEqual(final["phase"], "stopped", "线程回来后必须落到 stopped")
        stops = [r for r in rows(self.store.root)
                 if r["type"] == engine_loop_log.STOP_TYPE]
        self.assertEqual(len(stops), 2, "stalled -> stopped 是真实迁移，必须追加")
        self.assertEqual([r["result"] for r in stops], ["stalled", "stopped"])


class EnabledOnlyWhenWired(Bench):
    async def test_no_engine_no_watchdog(self):
        rn = runner.Runner(loop_log_root=self.store.root)
        rn.register("source", lambda: {"ok": True}, interval=0.01)
        await rn.start()
        self.assertFalse(rn.has_watchdog)
        await rn.stop()

    async def test_no_root_no_watchdog(self):
        rn = runner.Runner()
        rn.register("engine", lambda: {"ok": True}, interval=0.01)
        await rn.start()
        self.assertFalse(rn.has_watchdog, "没有 loop_log_root 就不许起 watchdog")
        await rn.stop()

    async def test_a_write_failure_is_a_warning_not_a_crash(self):
        rn, spy, clock, gate, started = _blocked_engine(self)
        comp = rn.component("engine")
        err = io.StringIO()
        try:
            with mock.patch.object(engine_loop_log, "stall",
                                   side_effect=OSError("disk full")), \
                    mock.patch("sys.stderr", err):
                await rn.start()
                await asyncio.to_thread(started.wait, 2.0)
                clock.value = comp.run_started_mono + 10.0
                await asyncio.sleep(POLL_WAIT)
                self.assertIn("engine stall log write failed", err.getvalue())
                self.assertTrue(comp.health.stalled, "写失败也要留下 stalled 标记")
                self.assertTrue(spy.calls, "health 仍必须被写")
        finally:
            gate.set()
            await asyncio.sleep(0.05)
            await rn.stop()

    async def test_a_row_written_false_is_a_warning_not_a_silent_stall(self):
        rn, spy, clock, gate, started = _blocked_engine(self)
        comp = rn.component("engine")
        row = {"type": engine_loop_log.STALL_TYPE, "written": False,
               "write_error": "OSError: disk full",
               "stack_write_error": "OSError: read-only"}
        err = io.StringIO()
        try:
            with mock.patch.object(engine_loop_log, "stall", return_value=row), \
                    mock.patch("sys.stderr", err):
                await rn.start()
                await asyncio.to_thread(started.wait, 2.0)
                clock.value = comp.run_started_mono + 10.0
                await asyncio.sleep(POLL_WAIT)
                text = err.getvalue()
                self.assertIn("engine stall log write failed", text)
                self.assertIn("disk full", text)
                self.assertIn("read-only", text)
                self.assertTrue(comp.health.stalled)
        finally:
            gate.set()
            await asyncio.sleep(0.05)
            await rn.stop()


class _HealthSpy:
    """A round source that only records ``write_health`` calls."""

    def __init__(self):
        self.calls: list[dict] = []

    def write_health(self, **fields):
        self.calls.append(fields)


if __name__ == "__main__":
    unittest.main()
