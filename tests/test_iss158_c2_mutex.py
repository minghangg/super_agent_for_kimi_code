"""#158: the C2 leg must not become a second reader beside the old daemon.

#124 A7 named five writers that must not run twice. Four were closed; the fifth
was ``old decide_watch``, and it was left as a *convention*: the old daemon takes
an OS lock on ``decide_watch.lock``, and the launcher never asked. So both legs
consumed the same state root - ``delivery_watch_state.json`` and
``decision_watch.log`` appended twice, which is the split brain the lock exists
to prevent.

The probe's verdict is the **OS trial lock and nothing else** (ruling on #158 r2,
answer A). A pid is a message, never a gate: a record that cannot be read, or one
naming a process that has already exited, must still refuse. Otherwise the OS
verdict silently degrades into a pid verdict, and a stale pid lets a second
reader in - the exact failure the ticket was filed for.

Each test below is written to go red for a specific wrong implementation, named
in its docstring. Run:

    python -m pytest tests/test_iss158_c2_mutex.py -q
"""
from __future__ import annotations

import asyncio
import unittest
from pathlib import Path

from iss158_support import Fixture

from super_agent import runner
from super_agent.launcher_parts import c2


class TheOsVerdictIsTheOnlyGate(Fixture):
    """A1, A4, A5, N7: ``held`` comes from the trial lock; the pid never decides."""

    def test_a_live_holder_is_refused(self):
        """A1. The whole ticket: the launcher must not join a running daemon."""
        self.hold({"pid": 4242, "started_at": "2026-12-02T11:00:00"})
        held, holder = c2.lock_holder(self.lock_path)
        self.assertTrue(held, "旧 daemon 持锁时必须判为被持有")
        self.assertEqual(holder, "4242", "拒绝原因必须能报出持有者 pid")

        with self.assertRaises(RuntimeError) as caught:
            self.leg().prepare()
        message = str(caught.exception)
        self.assertIn("pid=4242", message)
        self.assertIn("C2 腿拒绝启动", message)

    def test_an_unreadable_record_still_refuses(self):
        """A5/N6. A record nobody can parse must not become a free lock."""
        self.hold(b"\0garbage-not-json")
        held, holder = c2.lock_holder(self.lock_path)
        self.assertTrue(held, "pid 解析失败不得降低为「放行」")
        self.assertEqual(holder, c2.PID_UNKNOWN)

        with self.assertRaises(RuntimeError) as caught:
            self.leg().prepare()
        self.assertIn(f"pid={c2.PID_UNKNOWN}", str(caught.exception))

    def test_a_dead_pid_in_the_record_still_refuses(self):
        """N7. The discriminating case: pid liveness must not override the OS.

        The record names a pid that cannot be alive (``0``), so an implementation
        that asks ``pidlock.process_alive`` - or any other pid probe - sees "not
        running" and lets the leg start. The OS says the byte is owned, and the
        OS is the only authority, so this must refuse.
        """
        self.hold({"pid": 0, "started_at": "2026-12-02T11:00:00"})
        held, holder = c2.lock_holder(self.lock_path)
        self.assertTrue(held, "pid 已退出不构成放行理由：判据是 OS 锁")
        self.assertEqual(holder, "0")

        with self.assertRaises(RuntimeError):
            self.leg().prepare()

    def test_a_stale_lock_is_released_not_refused(self):
        """A4/N8. The old daemon not running is the normal state."""
        self.hold({"pid": 4242})
        self.release_all()                  # the daemon exits, file stays behind
        self.assertTrue(self.lock_path.exists(), "陈旧锁：文件必须还在")

        self.assertEqual(c2.lock_holder(self.lock_path), (False, ""))
        waits, port = self.leg().prepare()   # must not raise
        self.assertEqual(waits, 0.0)
        self.assertEqual(port, self.bus.PORT)

    def test_a_missing_file_is_free_and_is_not_created(self):
        """A3/N3. A read-only probe must not leave a lock file behind."""
        self.assertFalse(self.lock_path.exists())
        self.assertEqual(c2.lock_holder(self.lock_path), (False, ""))
        self.assertFalse(self.lock_path.exists(), "探测创建了锁文件")


class TheProbeIsReadOnly(Fixture):
    """A2/N3: same bytes, same size, and the lock is still takeable after."""

    def test_the_probe_leaves_the_record_byte_identical(self):
        self.hold({"pid": 4242, "started_at": "2026-12-02T11:00:00"})
        before = self.lock_path.stat()
        before_bytes = self._read_from(1)

        for _ in range(3):                  # idempotent, not one-shot
            self.assertTrue(c2.lock_holder(self.lock_path)[0])

        after = self.lock_path.stat()
        self.assertEqual(before.st_size, after.st_size, "探测改变了文件大小")
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns, "探测写了文件")
        self.assertEqual(before_bytes, self._read_from(1), "探测改写了记录")

    def test_the_trial_lock_is_released_immediately(self):
        """N3. A held trial byte would make the next probe see a phantom owner."""
        self.assertFalse(self.lock_path.exists())
        self.assertEqual(c2.lock_holder(self.lock_path), (False, ""))
        self.hold()                          # raises OSError if the byte is kept
        self.assertTrue(c2.lock_holder(self.lock_path)[0],
                        "真持有者上锁后，探测必须判为被持有")

    def test_a_free_file_is_still_usable_after_the_trial(self):
        self.lock_path.write_bytes(b'{"pid": 1}')
        self.assertEqual(c2.lock_holder(self.lock_path), (False, ""))
        self.hold()
        self.assertTrue(c2.lock_holder(self.lock_path)[0])

    def _read_from(self, offset: int) -> bytes:
        fh = self.lock_path.open("rb")
        try:
            fh.seek(offset)
            return fh.read()
        finally:
            fh.close()


class TheRefusalStaysOnThisLeg(Fixture):
    """A6/N5: one leg down, five legs up, and the launcher does not exit."""

    def test_the_row_records_the_refusal_and_the_others_stay_up(self):
        self.hold({"pid": 4242})

        async def run() -> dict:
            rn = runner.Runner()
            rn.register("decide_watch", self.leg(), kind=runner.THREAD,
                        interval=3600.0)
            rn.register("engine", lambda: None, kind=runner.THREAD,
                        interval=3600.0)
            rn.register("reporter", lambda: None, kind=runner.THREAD,
                        interval=3600.0)
            await rn.start()
            await _settled(rn, "decide_watch")
            health = rn.health()
            await asyncio.wait_for(rn.stop(), timeout=10)
            return health

        health = asyncio.run(run())
        row = health["components"]["decide_watch"]
        self.assertFalse(row["running"], "持锁时 C2 腿不得报 running")
        self.assertIn("pid=4242", row["last_error"])
        self.assertIn("C2 腿拒绝启动", row["last_error"])
        self.assertTrue(health["running"], "launcher 整体不得退出")
        for name in ("engine", "reporter"):
            other = health["components"][name]
            self.assertEqual(other["last_error"], "", name)
            self.assertTrue(other["started"], name)


async def _settled(rn, name: str, tries: int = 500) -> None:
    """Wait until the leg's first round has been judged - no fixed sleep.

    ``tries × 10 ms`` = 5 s, against a measured first round of a few ms: the
    condition returns immediately on the happy path, and the bound only decides
    how long a genuinely stuck round is given before the test says so.
    """
    for _ in range(tries):
        row = rn.health()["components"][name]
        if row["runs"] and not row["running"]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{name} 的首轮未在 5s 内结束")


class TheLegStillRunsWithoutAHolder(Fixture):
    """A3/N1/N2/N8: the guarded path must not swallow a healthy round."""

    def test_a_clean_root_runs_and_consumes(self):
        from super_agent import decide_watch as dw

        calls: list[dict] = []
        original = dw.delivery_tick
        dw.delivery_tick = lambda **kwargs: calls.append(kwargs) or {}
        try:
            waits, port = self.leg().prepare()
            self.assertEqual((waits, port), (0.0, self.bus.PORT))
            self.leg()()
        finally:
            dw.delivery_tick = original
        self.assertEqual(len(calls), 1, "无锁时 delivery_tick 必须执行")

    def test_a_held_lock_stops_the_round_before_it_consumes(self):
        """N1/N2. The refusal must be *before* any consumption."""
        from super_agent import decide_watch as dw

        self.hold({"pid": 4242})
        # A2's two files, as the old daemon would have written them.
        state_file = self.state / "delivery_watch_state.json"
        log_file = self.state / "decision_watch.log"
        state_file.write_text('{"baseline_established": true, "offset": 0}',
                              encoding="utf-8")
        log_file.write_text("old daemon was here\n", encoding="utf-8")
        before = (state_file.stat().st_mtime_ns, log_file.stat().st_mtime_ns,
                  state_file.read_bytes(), log_file.read_bytes())

        calls: list[dict] = []
        original = dw.delivery_tick
        dw.delivery_tick = lambda **kwargs: calls.append(kwargs) or {}
        try:
            with self.assertRaises(RuntimeError):
                self.leg()()
        finally:
            dw.delivery_tick = original

        self.assertEqual(calls, [], "持锁时仍执行了 delivery_tick ⇒ 双写")
        after = (state_file.stat().st_mtime_ns, log_file.stat().st_mtime_ns,
                 state_file.read_bytes(), log_file.read_bytes())
        self.assertEqual(before, after,
                         "launcher 启动改动了旧 daemon 的两个文件")


class TheProbeDoesNotCrashTheHost(Fixture):
    """A6/N9: an unusable lock path is this leg's error, not the host's."""

    def test_an_unopenable_path_refuses_this_leg_only(self):
        blocked = self.state / "blocked"
        blocked.mkdir()                       # a directory: open("rb") fails

        with self.assertRaises(RuntimeError) as caught:
            c2.lock_holder(blocked)
        self.assertIn("无法读取", str(caught.exception))

        async def run() -> dict:
            rn = runner.Runner()
            rn.register("decide_watch", self.leg(lock_path=blocked),
                        kind=runner.THREAD, interval=3600.0)
            rn.register("engine", lambda: None, kind=runner.THREAD,
                        interval=3600.0)
            await rn.start()
            await _settled(rn, "decide_watch")
            health = rn.health()
            await asyncio.wait_for(rn.stop(), timeout=10)
            return health

        health = asyncio.run(run())
        row = health["components"]["decide_watch"]
        self.assertIn("无法读取", row["last_error"])
        self.assertTrue(health["running"], "探测失败把 launcher 拖崩了")
        self.assertEqual(health["components"]["engine"]["last_error"], "")


class NoSecondLivenessProbe(unittest.TestCase):
    """A8/N4: ``c2.py`` must not grow a second opinion about pids."""

    def test_the_module_does_not_probe_pid_liveness(self):
        source = Path(c2.__file__).read_text(encoding="utf-8")
        for banned in ("tasklist", "os.kill", "psutil", "ProcessLookupError",
                       "process_alive"):
            self.assertNotIn(banned, source,
                             f"c2.py 出现第二份存活判据：{banned}")


if __name__ == "__main__":
    unittest.main()
