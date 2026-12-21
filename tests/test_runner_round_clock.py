"""The runner publishes when a round **ended**, success or not.

Why this file exists: ``ComponentHealth`` had ``last_started_at`` and
``last_success_at`` but no end-of-run instant, so ``Runner.health()`` could not
answer "when did the loop last move" - and a loop whose every round fails looked
identical to one that had never run. The clock is recorded on the component and
**copied** by ``health()``; it is never recomputed there.

Every test pins ``components.now`` to a fixed sequence: a real clock can return
the same second for start and finish, which would let a broken implementation
pass by coincidence.

Run: ``python -m pytest tests/test_runner_round_clock.py -q``
"""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest import mock

from super_agent import runner
from super_agent.runner_parts import components

STAMPS = [f"2026-12-08T00:00:{i:02d}Z" for i in range(1, 60)]


def fixed_clock(stamps=None):
    """Patch ``components.now`` with a fixed, strictly increasing sequence."""
    seq = iter(list(stamps or STAMPS))
    return mock.patch.object(components, "now", side_effect=lambda: next(seq))


def engine_runner(body, **kwargs):
    rn = runner.Runner()
    rn.register("engine", body, kind=runner.THREAD, interval=0.01,
                budget=kwargs.pop("budget", 5.0), **kwargs)
    return rn


class SuccessAndFailureDiffer(unittest.IsolatedAsyncioTestCase):
    async def test_a_successful_round_moves_both_clocks(self):
        with fixed_clock() as _clock:
            rn = engine_runner(lambda: {"ok": True})
            result = await rn.trigger("engine")
        self.assertTrue(result["ok"])
        health = rn.health()
        self.assertEqual(health["round_seq"], 1)
        self.assertEqual(health["last_round_at"], STAMPS[1],
                         "结束时刻必须是 finally 里记的那一次")
        row = health["components"]["engine"]
        self.assertEqual(row["last_finished_at"], STAMPS[1])
        self.assertEqual(row["last_success_at"], STAMPS[2])

    async def test_a_failed_round_moves_the_round_clock_only(self):
        def boom():
            raise RuntimeError("round blew up")

        with fixed_clock():
            rn = engine_runner(boom)
            result = await rn.trigger("engine")
        self.assertFalse(result["ok"])
        health = rn.health()
        self.assertEqual(health["round_seq"], 1)
        self.assertEqual(health["last_round_at"], STAMPS[1],
                         "失败的轮次也推进了时钟")
        row = health["components"]["engine"]
        self.assertEqual(row["last_finished_at"], STAMPS[1])
        self.assertEqual(row["last_success_at"], "", "失败不许冒充成功")
        self.assertIn("RuntimeError", row["last_error"])

    async def test_before_the_first_round_nothing_is_claimed(self):
        rn = engine_runner(lambda: {"ok": True})
        health = rn.health()
        self.assertEqual(health["round_seq"], 0)
        self.assertNotIn("last_round_at", health)
        self.assertEqual(health["components"]["engine"]["last_finished_at"], "")

    async def test_no_engine_component_publishes_no_round_clock(self):
        rn = runner.Runner()
        rn.register("source", lambda: {"ok": True}, interval=0.01)
        health = rn.health()
        self.assertNotIn("round_seq", health)
        self.assertNotIn("last_round_at", health)


class HealthIsAPureRead(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_health_calls_are_identical(self):
        with fixed_clock():
            rn = engine_runner(lambda: {"ok": True})
            await rn.trigger("engine")
        first = rn.health()
        second = rn.health()
        third = rn.health()
        self.assertEqual(first, second)
        self.assertEqual(second, third)
        self.assertEqual(first["components"]["engine"]["runs"], 1)

    async def test_a_stall_does_not_refresh_the_round_clock(self):
        release = threading.Event()
        try:
            with fixed_clock():
                rn = engine_runner(lambda: release.wait(5.0), budget=0.05)
                await rn.start()
                await asyncio.sleep(0.05)
                final = await rn.stop()
                read_again = rn.health()
            self.assertEqual(final["phase"], "stalled")
            self.assertIn("engine", final["stalled"])
            self.assertEqual(final["components"]["engine"]["last_finished_at"], "",
                             "线程未结束就不许记结束时刻")
            self.assertNotIn("last_round_at", final)
            self.assertEqual(final, read_again, "读一次 health 不许改任何字段")
        finally:
            release.set()
            await asyncio.sleep(0.05)


class ServiceRunsAreRecorded(unittest.IsolatedAsyncioTestCase):
    async def test_a_crashed_service_records_its_end(self):
        async def body(stop_event):
            raise RuntimeError("service died")

        with fixed_clock():
            comp = components.Component("wss", body, kind=components.SERVICE)
            with self.assertRaises(RuntimeError):
                await comp.serve(asyncio.Event())
        self.assertEqual(comp.health.last_finished_at, STAMPS[1])
        self.assertEqual(comp.health.last_success_at, "")

    async def test_a_cancelled_service_records_its_end(self):
        async def body(stop_event):
            await stop_event.wait()

        with fixed_clock():
            comp = components.Component("wss", body, kind=components.SERVICE)
            task = asyncio.create_task(comp.serve(asyncio.Event()))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(comp.health.last_finished_at, STAMPS[1])
        self.assertEqual(comp.health.last_success_at, "")


if __name__ == "__main__":
    unittest.main()
