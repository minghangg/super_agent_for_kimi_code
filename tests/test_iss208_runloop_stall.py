"""#208 P4-5: ``run_loop`` itself notices a hung round.

``cli run`` calls :func:`super_agent.runloop.run_loop`, which used to call
``engine.run_once`` synchronously with no watchdog: a round that never returned
left no heartbeat, no trail row and no health note. This file drives the **real**
loop with the **real** engine, store and a blocking source:

* a round blocked past ``interval * 3`` writes ``health.json`` (degraded, the
  stall text), one stall row and one stack file, and the loop still exits once
  the round is released;
* a normal short round writes no stall at all;
* the same blocked round is captured once, however many polls it survives.

Only the public surface is used: ``runloop.run_loop``, ``health.read``,
``engine_loop_log.read_rows``. The polling loop is 0.02 s against a *state*
change (a file appearing), never a fixed sleep for the threshold.

Run: ``python -m pytest tests/test_iss208_runloop_stall.py -q``
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from super_agent import config, engine_loop_log, health, runloop
from super_agent.engine import Engine
from super_agent.github_source import NullSource
from super_agent.store import Store

#: Short interval: the stall limit is ``interval * 3`` = 0.06 s.
INTERVAL = 0.02

#: For a *real* round the limit must sit above the round's own cost (a health
#: write runs a ``git`` probe, ~0.1 s), so a normal round is never a stall.
SHORT_INTERVAL = 0.5

#: Poll the *state* (a file, a row), not the clock.
POLL = 0.02
TRIES = 150


class BlockingSource(NullSource):
    """Blocks the first round inside ``issues()`` until the test releases it."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def issues(self, limit: int = 100):
        self.started.set()
        self.release.wait(5.0)
        return []


class _Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, source):
        cfg = config.load(None, {
            "github": {"source": "none"},
            "engine": {"archived_crosscheck": False,
                       "session_events_path": str(self.root / "events.jsonl")},
        })
        return Engine(cfg, self.store, source)

    def start_loop(self, engine, **kwargs):
        """Run ``run_loop`` on a worker thread and hand back its join handle."""
        out: dict = {}

        def target():
            out["result"] = runloop.run_loop(engine, self.store, **kwargs)

        thread = threading.Thread(target=target, name="run-loop", daemon=True)
        thread.start()
        return thread, out

    def wait_for(self, predicate):
        """Poll a state change; ``False`` when it never lands."""
        for _ in range(TRIES):
            if predicate():
                return True
            threading.Event().wait(POLL)
        return False

    def stall_rows(self):
        rows = engine_loop_log.read_rows(
            engine_loop_log.path_for(self.store.root))
        return [row for row in rows
                if row["type"] == engine_loop_log.STALL_TYPE]

    def stack_files(self):
        return sorted(self.store.root.glob("engine_stall_*.txt"))


class BlockedRound(_Bench):
    def test_a_round_past_the_threshold_leaves_health_row_and_stack(self):
        source = BlockingSource()
        engine = self.engine(source)
        thread, out = self.start_loop(engine, interval=INTERVAL, max_rounds=1)
        try:
            self.assertTrue(source.started.wait(2.0), "第一轮必须真的开始")

            def stalled_health():
                snap = health.read(self.store.health_path)
                return bool(snap.get("last_error"))

            self.assertTrue(self.wait_for(stalled_health),
                            "超过 interval*3 必须写出 health")
            snap = health.read(self.store.health_path)
            self.assertTrue(snap["degraded"])
            self.assertIn("engine round 1", snap["last_error"])

            self.assertTrue(self.wait_for(lambda: self.stall_rows()))
            stalls = self.stall_rows()
            self.assertEqual(len(stalls), 1, "一条 stall 行")
            self.assertEqual(stalls[0]["round_seq"], 1)
            self.assertEqual(stalls[0]["stalled"], ["engine"])
            self.assertIn("interval*3", stalls[0]["reason"])
            stack = self.store.root / stalls[0]["stack_file"]
            self.assertTrue(stack.is_file(), "必须落一个独立栈文件")
            text = stack.read_text(encoding="utf-8")
            self.assertIn("test_iss208_runloop_stall.py", text)
            self.assertIn("in issues", text)
        finally:
            source.release.set()
            thread.join(5.0)

        self.assertFalse(thread.is_alive(), "释放后 run_loop 必须退出")
        self.assertEqual(out["result"]["rounds"], 1)
        self.assertEqual(out["result"]["exit_code"], 0)
        self.assertEqual(out["result"]["reason"], "max_rounds")
        # A deliberate stop is not a stall: the loop ended cleanly.
        rows = engine_loop_log.read_rows(
            engine_loop_log.path_for(self.store.root))
        self.assertTrue(engine_loop_log.is_clean_stop(rows))

    def test_the_same_round_is_captured_once(self):
        source = BlockingSource()
        engine = self.engine(source)
        thread, out = self.start_loop(engine, interval=INTERVAL, max_rounds=1)
        try:
            self.assertTrue(source.started.wait(2.0))
            self.assertTrue(self.wait_for(lambda: self.stall_rows()))
            # Several real polls over the same blocked round: still one capture.
            threading.Event().wait(0.2)
            self.assertEqual(len(self.stall_rows()), 1, "同一个 round 只抓一次")
            self.assertEqual(len(self.stack_files()), 1)
        finally:
            source.release.set()
            thread.join(5.0)
        self.assertEqual(out["result"]["exit_code"], 0)


class ShortRounds(_Bench):
    def test_a_normal_round_writes_no_stall(self):
        engine = self.engine(NullSource())
        out = runloop.run_loop(engine, self.store, interval=SHORT_INTERVAL,
                               max_rounds=3, sleep=lambda _s: None)
        self.assertEqual(out["rounds"], 3)
        self.assertEqual(out["exit_code"], 0)
        self.assertEqual(self.stall_rows(), [], "短轮次不许有 stall 行")
        self.assertEqual(self.stack_files(), [], "短轮次不许有栈文件")
        snap = health.read(self.store.health_path)
        # The engine's own session-stream note may degrade health here; the
        # stall is the one text this test forbids.
        self.assertNotIn("engine round", snap["last_error"])


if __name__ == "__main__":
    unittest.main()
