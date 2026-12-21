"""P5-2 (S3 leftover): a headless project process retires itself on a dead lease.

The invariant is "the controller must not die unnoticed". S3 lets the *next*
controller stop an expired child; if none comes, the child is an orphan. This
module pins the child's own half:

1. ``revoked`` and ``expired`` both request the **ordinary** stop (the same
   ``stop.set()`` a signal uses), so the clean-stop path writes ``running=false``
   and releases ``engine.pid``;
2. a process that never had a lease (legacy / hand start) disables the guard -
   zero behaviour change;
3. an unreadable lease stops after N consecutive failures, a transient one does
   not; a vanished lease stops one TTL after its last sighting;
4. the guard never crashes the host, and a normal stop cancels it;
5. ``cmd_run`` arms the guard **only** for ``--headless``.

Everything is driven by an injected clock and an injected reader; no process is
started and every case finishes in milliseconds.

Run: ``python -m pytest tests/test_p5_5_lease_guard.py -q``
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import fleet_lease, launcher
from super_agent.launcher_parts import lease_guard


class _Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = float(start)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += float(seconds)


class _Harness(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="p5lg_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clock = _Clock()
        self.stops: list[str] = []
        self.rows: list[dict] = []
        self.snapshots: list[tuple[dict, str]] = []
        self.reader = self._read
        self.guard = lease_guard.LeaseGuard(
            self.root, self.stops.append, now=self.clock,
            sleep=self._sleep, read=lambda: self.reader(),
            log=self.rows.append)

    def _sleep(self, _seconds):
        # The clock advances instead of waiting, but the call must still **yield
        # once**: a fake that returns an already-complete coroutine makes the
        # poll loop spin through many cycles inside one event-loop step, so a
        # cancel could never be delivered in between (measured).
        self.clock.advance(lease_guard.DEFAULT_INTERVAL_S)
        return asyncio.sleep(0)

    def _read(self):
        path = fleet_lease.lease_path(self.root)
        if not path.is_file():
            return {}, ""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {}, f"{type(exc).__name__}: {exc}"
        return (data if isinstance(data, dict) else {}), ""

    def write_lease(self, **overrides) -> dict:
        record = {"project_key": "alpha", "pid": 4242, "cmdline_hash": "h",
                  "generation": "g1", "ttl_s": 90.0, "ts": self.clock()}
        record.update(overrides)
        fleet_lease.write(self.root, record, now=float(record["ts"]))
        return record


class TestStopOnRevoked(_Harness):
    def test_a_revoked_lease_requests_the_ordinary_stop(self):
        self.write_lease()
        fleet_lease.revoke(self.root, reason="controller stop", now=self.clock())
        verdict, reason = self.guard.check()
        self.assertEqual(verdict, lease_guard.STOP)
        self.assertIn("撤销", reason)

    def test_a_fresh_lease_continues(self):
        self.write_lease()
        self.assertEqual(self.guard.check(), (lease_guard.CONTINUE, ""))

    def test_an_expired_lease_stops_after_the_grace_window(self):
        self.write_lease(ts=self.clock() - 500)
        self.clock.advance(1)
        # First sighting opens the grace window: keep running.
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.assertEqual(self.rows[-1]["result"], "expired")
        self.clock.advance(self.guard._grace_seconds() + 1)
        self.assertEqual(self.guard.check()[0], lease_guard.STOP)
        self.assertIn("持续", self.guard.reason)

    def test_an_expired_lease_within_the_grace_window_keeps_running(self):
        self.write_lease(ts=self.clock() - 500)
        self.clock.advance(1)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.clock.advance(self.guard._grace_seconds() - 1)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.assertEqual(self.stops, [], "宽限内不得自停")

    def test_a_renewed_lease_closes_the_expired_window(self):
        self.write_lease(ts=self.clock() - 500)
        self.clock.advance(1)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.write_lease()          # controller came back and renewed
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.clock.advance(self.guard._grace_seconds() * 2)
        self.assertEqual(self.stops, [], "续租后不得在旧窗口上自停")

    def test_the_guard_reuses_fleet_lease_expiry(self):
        """One expiry rule: the same call the controller makes decides here."""
        record = self.write_lease(ts=self.clock() - 500)
        self.assertTrue(fleet_lease.expired(record, now=self.clock() + 1))
        self.clock.advance(1)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.clock.advance(self.guard._grace_seconds() + 1)
        self.assertEqual(self.guard.check()[0], lease_guard.STOP)

    def test_a_detached_lease_is_not_expired(self):
        self.write_lease(ts=self.clock() - 10_000, detached=True)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)


class TestAbsenceDisablesTheGuard(_Harness):
    def test_no_lease_file_ever_disables_after_the_grace_window(self):
        verdict, _reason = self.guard.check()
        self.assertEqual(verdict, lease_guard.CONTINUE)
        self.clock.advance(lease_guard.DEFAULT_GRACE_S + 1)
        self.assertEqual(self.guard.check()[0], lease_guard.DISABLED)
        self.assertFalse(self.guard.enabled)
        self.assertEqual(self.stops, [], "没有 fleet 启动的进程被误停")

    def test_the_disabled_verdict_changes_no_behaviour(self):
        self.clock.advance(lease_guard.DEFAULT_GRACE_S + 1)
        self.assertEqual(self.guard.check()[0], lease_guard.DISABLED)
        asyncio.run(self.guard.run())
        self.assertEqual(self.stops, [])

    def test_a_lease_that_vanishes_stops_after_one_ttl(self):
        self.write_lease()
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        fleet_lease.lease_path(self.root).unlink()
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.clock.advance(lease_guard.DEFAULT_INTERVAL_S * 20)
        verdict, reason = self.guard.check()
        self.assertEqual(verdict, lease_guard.STOP)
        self.assertIn("消失", reason)


class TestReadFailuresAreBounded(_Harness):
    def test_one_bad_read_does_not_stop(self):
        self.write_lease()
        (fleet_lease.lease_path(self.root)).write_text("{ broken", encoding="utf-8")
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.assertEqual(self.rows[-1]["result"], "read_failed")

    def test_three_consecutive_bad_reads_stop_like_expired(self):
        self.write_lease()
        (fleet_lease.lease_path(self.root)).write_text("{ broken", encoding="utf-8")
        verdicts = [self.guard.check()[0] for _ in range(3)]
        self.assertEqual(verdicts,
                         [lease_guard.CONTINUE, lease_guard.CONTINUE,
                          lease_guard.STOP])
        self.assertIn("按过期处理", self.guard.reason)

    def test_a_good_read_resets_the_failure_streak(self):
        self.write_lease()
        path = fleet_lease.lease_path(self.root)
        path.write_text("{ broken", encoding="utf-8")
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        self.write_lease()
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE)
        path.write_text("{ broken", encoding="utf-8")
        self.assertEqual(self.guard.check()[0], lease_guard.CONTINUE,
                         "成功一次后失败计数没有清零")

    def test_a_reader_that_raises_is_a_counted_failure(self):
        def explode():
            raise OSError("disk gone")

        self.guard._read = explode
        verdicts = [self.guard.check()[0] for _ in range(3)]
        self.assertEqual(verdicts[-1], lease_guard.STOP)


class TestTheLoopCallsTheStopSeam(_Harness):
    def test_a_revoked_lease_wakes_the_stop_event(self):
        self.write_lease()
        fleet_lease.revoke(self.root, now=self.clock())
        asyncio.run(asyncio.wait_for(self.guard.run(), timeout=5))
        self.assertEqual(len(self.stops), 1)
        self.assertIn("撤销", self.stops[0])

    def test_the_stop_is_logged_as_an_event_row(self):
        self.write_lease()
        fleet_lease.revoke(self.root, now=self.clock())
        asyncio.run(self.guard.run())
        self.assertIn("stop", [row["result"] for row in self.rows])

    def test_a_raising_stop_seam_does_not_escape(self):
        def boom(_reason):
            raise RuntimeError("event loop is gone")

        self.guard._request_stop = boom
        self.write_lease()
        fleet_lease.revoke(self.root, now=self.clock())
        asyncio.run(self.guard.run())        # must not raise
        self.assertIn("request_failed", [row["result"] for row in self.rows])

    def test_a_normal_stop_cancels_the_poll(self):
        """No lease → the loop yields until cancelled; cancel ends it cleanly."""
        self.write_lease()

        async def scenario():
            task = asyncio.create_task(self.guard.run())
            await asyncio.sleep(0)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(scenario())
        self.assertEqual(self.stops, [])


class TestLauncherWiring(unittest.TestCase):
    """``cmd_run`` arms the guard only in headless mode (the zero-change path)."""

    @staticmethod
    def _spy(seen: dict):
        async def fake_serve(rn):
            seen["factory"] = getattr(rn, "lease_guard_factory", None)
            seen["store"] = getattr(rn, "lease_guard_store", None)
            return {"phase": "stopped", "components": {}}
        return fake_serve

    def _run_with_stub_runner(self, argv, seen: dict) -> int:
        from unittest import mock

        original = launcher.build_runner
        launcher.build_runner = lambda *a, **k: _StubRunner()
        try:
            with (mock.patch.object(launcher, "_serve_with_signals",
                                    self._spy(seen)),
                  TemporaryDirectory(prefix="p5lgw_") as tmp):
                return launcher.cmd_run(launcher.build_parser().parse_args(
                    ["--state-dir", tmp, "--source", "none", *argv]))
        finally:
            launcher.build_runner = original

    def test_headless_passes_the_guard_factory(self):
        seen: dict = {}
        self._run_with_stub_runner(
            ["run", "--headless", "--project", "alpha"], seen)
        self.assertIs(seen.get("factory"), lease_guard.install)
        self.assertIsNotNone(seen.get("store"), "守护没有拿到 runtime root")

    def test_non_headless_passes_no_guard(self):
        seen: dict = {}
        self._run_with_stub_runner(["run"], seen)
        self.assertIsNone(seen.get("factory"), "非 headless 启动装了租约守护")


class _StubRunner:
    def names(self):
        return ["engine", "decide_watch", "wss", "at", "reporter", "readapi",
                "workbench_ui"]

    def component(self, name):
        class _C:
            enabled = name in ("engine", "decide_watch")
        return _C()

    def health(self):
        return {}


class TestTheGuardUsesTheOrdinaryStopPath(unittest.TestCase):
    """End to end on the real loop: a revoked lease stops ``serve`` by itself."""

    def test_serve_returns_when_the_lease_is_revoked(self):
        from super_agent import runner

        with TemporaryDirectory(prefix="p5lgserve_") as tmp:
            root = Path(tmp)
            record = {"project_key": "alpha", "pid": 1, "cmdline_hash": "h",
                      "generation": "g1", "ttl_s": 5.0, "ts": time.time()}
            fleet_lease.write(root, record, now=time.time())
            fleet_lease.revoke(root, now=time.time())

            class _Store:
                pass

            store = _Store()
            store.root = root
            store.log_event = lambda _row: None

            class _Engine:
                def run_once(self):
                    return {"ok": True}

            rn = runner.Runner()
            rn.register("engine", _Engine().run_once, interval=3600)

            async def scenario():
                from super_agent.launcher_parts import lease_guard as lg

                original_init = lg.LeaseGuard.__init__

                def quick_init(self, *a, **k):
                    k.setdefault("interval_s", 0.01)
                    original_init(self, *a, **k)

                lg.LeaseGuard.__init__ = quick_init
                try:
                    rn.lease_guard_factory = lease_guard.install
                    rn.lease_guard_store = store
                    return await asyncio.wait_for(
                        launcher._serve_with_signals(rn), timeout=10)
                finally:
                    lg.LeaseGuard.__init__ = original_init

            health = asyncio.run(scenario())
        self.assertEqual(health["phase"], "stopped")
        self.assertFalse(health["running"])


if __name__ == "__main__":
    unittest.main()
