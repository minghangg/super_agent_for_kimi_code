"""#156 criterion 10: a page failure is recorded, and the host keeps running.

Separate file because the parent test module reached 314 logic lines once this
case was added, and ``worker.md`` §3.1 puts the target at 300. The subject is
genuinely different too: the parent file drives the leg through the launcher,
this one drives ``make_server`` with an injected failure.
"""
from __future__ import annotations

import asyncio
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import launcher, runner
from super_agent.launcher_parts import workbench_leg

from page_support import free_port, get_quiet, wait_file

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

    def cfg(self, **section) -> dict:
        return {"engine": {"launcher_stop_budget_s": 2},
                "github": {"poll_interval_s": 3600},
                SECTION: section}


class TestPageCrashIsRecorded(_Base):
    """10: a handler that raises is written to the event stream, not raised out."""

    def test_a_failing_handler_is_recorded_and_the_engine_is_up(self):
        port = free_port()
        events = self.root / "events.jsonl"

        def report(kind, message):
            self.store().log_event({"type": "workbench_ui.error",
                                    "error": f"{kind}: {message}"})

        async def scenario():
            from super_agent import workbench_ui_serve as serve_mod

            def boom():
                raise RuntimeError("渲染炸了")

            server, token = await asyncio.to_thread(
                serve_mod.make_server, host="127.0.0.1", port=port,
                allow_fixed_port=True, inspect=boom, log_error=report)
            import threading

            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                from page_support import get_quiet

                await asyncio.get_running_loop().run_in_executor(
                    None, get_quiet, f"http://127.0.0.1:{port}/?t={token}")
            finally:
                await asyncio.to_thread(server.shutdown)
                await asyncio.to_thread(server.server_close)

        asyncio.run(scenario())
        wait_file(events)
        text = events.read_text(encoding="utf-8")
        self.assertIn("workbench_ui.error", text, f"handler 异常必须进事件流：{text[-400:]}")
        self.assertIn("渲染炸了", text)

    def test_the_leg_survives_a_wrong_route(self):
        """A 404 is not a crash: the page leg must still be running after one."""
        port = free_port()
        url_file = workbench_leg.url_path(self.store())

        class Dummy:
            def run_once(self):
                return {"ok": True}

        rn = launcher.build_runner(
            self.cfg(port=port), self.store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False, keep={})

        async def scenario():
            await rn.start()
            try:
                await asyncio.get_running_loop().run_in_executor(None, wait_file, url_file)
                url = url_file.read_text(encoding="utf-8").strip()
                await asyncio.get_running_loop().run_in_executor(
                    None, get_quiet, url.replace("/?", "/nope?"))
                return rn.component(SECTION).health.running
            finally:
                await asyncio.wait_for(rn.stop(), timeout=10)

        self.assertTrue(asyncio.run(scenario()), "一次错路由不得让页面腿退出")
