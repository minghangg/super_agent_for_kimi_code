"""Real Engine integration for #208: a stall reaches health.json and disk."""
from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path

from super_agent import config, engine_loop_log, health, runner, stopcontrol
from super_agent.engine import Engine
from super_agent.github_source import NullSource
from super_agent.store import Store


class BlockingSource(NullSource):
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def issues(self, limit: int = 100):
        self.started.set()
        self.release.wait(5.0)
        return []


class RealStallHealth(unittest.IsolatedAsyncioTestCase):
    async def test_watchdog_writes_real_health_and_a_stack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "data")
            source = BlockingSource()
            cfg = config.load(None, {
                "github": {"source": "none"},
                "engine": {"archived_crosscheck": False,
                           "session_events_path": str(root / "events.jsonl")},
            })
            engine = Engine(cfg, store, source)
            host = runner.Runner(round_source=engine, loop_log_root=store.root)
            host.register("engine", engine.run_once, kind=runner.THREAD,
                          interval=0.01, budget=3.0, severity="critical")
            await host.start()
            try:
                self.assertTrue(await asyncio.to_thread(source.started.wait, 2.0))
                snap = {}
                for _ in range(100):
                    snap = health.read(store.health_path)
                    if snap.get("last_error"):
                        break
                    await asyncio.sleep(0.02)

                self.assertTrue(snap["degraded"])
                self.assertIn("engine round 1", snap["last_error"])
                self.assertIsNone(snap["last_loop_at"])
                rows = engine_loop_log.read_rows(
                    engine_loop_log.path_for(store.root))
                stalls = [row for row in rows
                          if row["type"] == engine_loop_log.STALL_TYPE]
                self.assertEqual(len(stalls), 1)
                stack = store.root / stalls[0]["stack_file"]
                self.assertTrue(stack.is_file())
                stack_text = stack.read_text(encoding="utf-8")
                self.assertIn("engine.py", stack_text)
                self.assertIn("name=asyncio_", stack_text)
            finally:
                source.release.set()
                await host.stop()

            stopcontrol.mark_clean_stop(store, engine, reason="test")
            stopped = health.read(store.health_path)
            self.assertEqual(stopped["phase"], "stopped")
            self.assertFalse(stopped["running"])


if __name__ == "__main__":
    unittest.main()
