"""The workbench page as a resident launcher leg (#156).

Every case drives the **production entry points** — ``launcher.build_runner``,
``Runner.start/stop``, a real socket and a real request — because the criteria
this ticket is judged on are all about behaviour the host either has or has not.
A unit test of the registration function would pass while the page never binds.

Mapping (#156 硬判据 → case):

1/9  start-stop, default resident .... ``TestResident``
2    fixed configurable port ......... ``TestPortConfig``
3    address obtainable, token safe ... ``TestAddressFile``
4    held port does not kill the host . ``TestPortHeld``
5    ``enabled: off`` is really off ... ``TestSwitchable``
6    GET still writes nothing ......... ``TestStillReadOnly``
7    reuse existing validation ........ ``TestReuse``
8/11 the page never stalls the loop ... ``TestEngineLoopUnaffected``
10   a page crash is recorded ......... ``TestPageCrashIsRecorded``
12/13 no new dependency ............... ``TestNoNewDependency``

Run: ``python -m pytest tests/test_iss156_workbench_leg.py -q``
"""
from __future__ import annotations

import asyncio
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import block, free_port, hammer, tree, wait_file

from super_agent import launcher, runner
from super_agent.launcher_parts import workbench_leg

ROOT = Path(__file__).resolve().parent.parent
SECTION = workbench_leg.SECTION


class _Leg(unittest.TestCase):
    """A scratch state root and a runner that can be started and stopped."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "data"
        self.root.mkdir(parents=True)
        # A deployment, not a bare directory: since #194 the page resolves its
        # configuration root through the workbench chain, so the fixture needs the
        # evidence that chain looks for (``events.jsonl`` under the runtime root
        # plus a workbench marker in the parent). Without it the leg still binds
        # and answers 503 — correct behaviour for an unresolvable root, and a
        # different subject from "a GET writes nothing".
        (self.root / "events.jsonl").write_text("", encoding="utf-8")
        self._held = []

    def tearDown(self) -> None:
        for sock in self._held:
            sock.close()
        self._tmp.cleanup()

    def cfg(self, **section) -> dict:
        """A config with nothing enabled except the page.

        ``launcher_stop_budget_s`` stays at two seconds: a stop that hangs is a
        stall, and a test that waits 30 s to learn that has localised nothing
        (``worker.md`` §3.0.1).
        """
        return {"engine": {"launcher_stop_budget_s": 2},
                "github": {"poll_interval_s": 3600},
                SECTION: section}

    def store(self):
        from super_agent.store import Store

        return Store(self.root)

    def build(self, *, enable=None, **section) -> runner.Runner:
        class Dummy:
            def run_once(self):
                return {"ok": True}

        return launcher.build_runner(
            self.cfg(**section), self.store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False,
            enable_workbench_ui=enable, keep={})

    def run_once(self, rn: runner.Runner, *, until=None):
        """Start, optionally wait for ``until`` on a thread, then stop.

        ``return`` must stay **outside** ``finally``: a ``return`` inside it
        discards whatever the ``try`` block raised, so a scenario that really
        blew up would be reported as a clean stop - and this function drives the
        load test, whose whole job is to notice that. Measured (ruff ``B012``):
        ``try: raise`` + ``finally: return`` answers ``ok``.
        """

        async def scenario():
            await rn.start()
            try:
                if until is not None:
                    await asyncio.get_running_loop().run_in_executor(None, until)
            finally:
                stopped = await asyncio.wait_for(rn.stop(), timeout=10)
            return stopped

        return asyncio.run(scenario())

    def row(self, health: dict) -> dict:
        return health["components"][SECTION]

    def url_of(self) -> str:
        return workbench_leg.url_path(self.store()).read_text(encoding="utf-8").strip()


# ------------------------------------------------------------------ 1, 2, 5, 9
class TestResident(_Leg):
    """9: no config section ⇒ the page is up. 2: the port is the configured one."""

    def test_default_port_is_58733(self):
        self.assertEqual(workbench_leg.DEFAULT_PORT, 58733)

    def test_without_a_config_section_the_page_listens(self):
        rn = self.build(port=free_port())
        self.assertTrue(rn.component(SECTION).enabled,
                        "enabled 缺省必须是 on（判据 9）")
        health = self.run_once(rn)
        self.assertTrue(self.row(health)["started"])
        self.assertEqual(self.row(health)["last_error"], "")

    def test_an_absent_section_still_means_on(self):
        for value in (None, "", "on"):
            self.assertTrue(workbench_leg.enabled(value), repr(value))
        for off in workbench_leg.OFF_VALUES:
            self.assertFalse(workbench_leg.enabled(off.upper()), off)


class TestPortConfig(_Leg):
    """2: a configured port takes effect; the default is 58733."""

    def test_configured_port_is_honoured(self):
        want = free_port()
        host, port = workbench_leg.settings(
            self.cfg(port=want), loopback_hosts=_loopback())
        self.assertEqual((host, port), ("127.0.0.1", want))

    def test_missing_port_means_the_default(self):
        _host, port = workbench_leg.settings(self.cfg(), loopback_hosts=_loopback())
        self.assertEqual(port, workbench_leg.DEFAULT_PORT)

    def test_a_bad_port_is_a_named_refusal_not_a_default(self):
        for bad in ("not-a-port", -1, 70000):
            with self.assertRaises(workbench_leg.WorkbenchLegError, msg=str(bad)):
                workbench_leg.settings(self.cfg(port=bad), loopback_hosts=_loopback())

    def test_a_public_host_is_refused(self):
        with self.assertRaises(workbench_leg.WorkbenchLegError) as caught:
            workbench_leg.settings(self.cfg(host="0.0.0.0"), loopback_hosts=_loopback())
        self.assertIn("0.0.0.0", str(caught.exception))


# ------------------------------------------------------------------ 5
class TestSwitchable(_Leg):
    """5: ``enabled: off`` and ``enable=False`` both leave a disabled row."""

    def test_off_registers_a_disabled_row(self):
        row = self.build(enabled="off").component(SECTION)
        self.assertFalse(row.enabled)
        self.assertEqual(row.health.last_error, "disabled",
                         "禁用必须留一行说明，不能留空")

    def test_the_force_flag_off_matches_the_config_switch(self):
        """``enable=False`` is the caller's switch and must leave the same row.

        Without this the ``enable is False`` branch is never reached by a test,
        and a defect there would sit behind the config check — measured: the
        config branch was covered by the case above, this one was not.
        """
        row = self.build(enable=False).component(SECTION)
        self.assertFalse(row.enabled)
        self.assertEqual(row.health.last_error, "disabled")

    def test_off_opens_no_port_and_writes_no_url(self):
        port = free_port()
        self.run_once(self.build(enabled="off", port=port))
        self.assertFalse(workbench_leg.url_path(self.store()).exists())
        probe = block(port)                      # nothing else is listening
        probe.close()


# ------------------------------------------------------------------ 3
class TestAddressFile(_Leg):
    """3: the URL lands in ``<state>/workbench_ui.url`` and the token nowhere else."""

    def test_the_url_names_the_live_port(self):
        port, url_file = free_port(), workbench_leg.url_path(self.store())
        self.run_once(self.build(port=port), until=lambda: wait_file(url_file))
        line = url_file.read_text(encoding="utf-8").strip()
        self.assertTrue(line.startswith(f"http://127.0.0.1:{port}/"), line)
        self.assertIn("?t=", line, "地址必须带令牌，否则拿不到页面")

    def test_the_token_is_not_in_the_event_stream(self):
        port, url_file = free_port(), workbench_leg.url_path(self.store())
        self.run_once(self.build(port=port), until=lambda: wait_file(url_file))
        token = self.url_of().split("?t=", 1)[1]
        events = self.root / "events.jsonl"
        text = events.read_text(encoding="utf-8") if events.exists() else ""
        self.assertNotIn(token, text, "令牌不许进 events.jsonl")

    def test_each_start_rewrites_the_file_instead_of_appending(self):
        port, url_file = free_port(), workbench_leg.url_path(self.store())
        for _ in range(2):
            self.run_once(self.build(port=port), until=lambda: wait_file(url_file))
        self.assertEqual(len(url_file.read_text(encoding="utf-8").splitlines()), 1)


# ------------------------------------------------------------------ 4
class TestPortHeld(_Leg):
    """4: a held port is a row naming the port, and the host still stops clean."""

    def test_a_held_port_is_reported_and_does_not_take_the_host_down(self):
        port = free_port()
        self._held.append(block(port))
        health = self.run_once(self.build(port=port))
        self.assertIn(str(port), self.row(health)["last_error"],
                      f"错误行必须点名端口，实际 {self.row(health)['last_error']!r}")
        self.assertIn("engine", health["components"], "其余腿必须仍然注册")
        self.assertEqual(health["phase"], "stopped",
                         f"端口被占不许让 host 停不下来：{health}")


# ------------------------------------------------------------------ 6
class TestStillReadOnly(_Leg):
    """6: a GET writes nothing under the workbench root (#148 判据 1).

    The snapshot is taken **around the request itself**, not around the runner:
    ``engine_loop.jsonl`` and ``workbench_ui.url`` are the runner's own start-up
    writes, and measuring them as page writes would make the assertion answer a
    different question. Everything under the root is compared, with no ignored
    path, so a write during the GET cannot hide behind one.
    """

    def test_a_get_leaves_the_tree_byte_identical(self):
        port, url_file = free_port(), workbench_leg.url_path(self.store())
        seen = {}

        def hit():
            wait_file(url_file)
            from page_support import get

            before = tree(self.root)
            seen["status"], seen["body"] = get(self.url_of())
            seen["before"], seen["after"] = before, tree(self.root)

        self.run_once(self.build(port=port), until=hit)
        self.assertEqual(seen["status"], 200)
        self.assertIn(b"<", seen["body"])
        self.assertEqual(seen["after"], seen["before"],
                         "GET 必须零写入（请求前后整树 mtime_ns/size 全等）")


# ------------------------------------------------------------------ 7
class TestReuse(_Leg):
    """7: ``host`` and the token come from the modules that already own them."""

    def test_the_loopback_set_is_the_serve_module_constant(self):
        from super_agent import workbench_ui_serve

        with self.assertRaises(workbench_leg.WorkbenchLegError):
            workbench_leg.settings(
                self.cfg(host="192.168.1.5"),
                loopback_hosts=workbench_ui_serve.LOOPBACK_HOSTS)

    def test_the_leg_holds_no_second_loopback_list(self):
        source = Path(workbench_leg.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"127.0.0.1", "::1"', source, "不许写第二份 loopback 名单")
        self.assertNotIn("0.0.0.0", source)

    def test_the_token_comes_from_secrets(self):
        from super_agent import workbench_ui_serve

        _server, token = workbench_ui_serve.make_server(allow_fixed_port=True, port=0)
        self.assertGreaterEqual(len(token), 20, "令牌必须由 secrets 生成")


# ------------------------------------------------------------------ 8, 11
class TestEngineLoopUnaffected(_Leg):
    """8/11: 20 concurrent ``GET /`` must not put the render on the loop.

    **Why the measurement is loop turnaround, not the sleep gap.** A first
    version compared ``asyncio.sleep(0.02)`` beat gaps baseline-vs-loaded and
    reported a flat 50 % rise with *and* without load: Windows quantises a sleep
    to 15.6 ms, measured 16/32 ms at ``sleep=20ms``, 16 ms at ``sleep=5ms`` and
    ``sleep=1ms`` alike, while the loop's own ``call_soon`` turnaround stayed at
    **0.0 ms (p95 0.0 ms)** under the same load. The gap was the OS clock, not
    the page — a red there is a false accusation and a green a false clearance.

    What the criterion asks is "the 95 ms render does not run on the loop", and
    that is exactly what a blocked loop shows: measured **219 ms** turnaround
    with the render moved onto the loop, 0.0 ms with it in the handler thread.
    """

    def test_twenty_parallel_renders_never_block_the_loop(self):
        port = free_port()
        page = self.build(port=port).component(SECTION)
        url_file = workbench_leg.url_path(self.store())

        async def scenario():
            gaps, latency = [], []

            async def beat(stop_event):
                last = time.monotonic()
                while not stop_event.is_set():
                    await asyncio.sleep(0.02)
                    now = time.monotonic()
                    gaps.append(now - last)
                    last = now

            async def turnaround(stop_event):
                loop = asyncio.get_running_loop()
                while not stop_event.is_set():
                    start = time.monotonic()
                    fut = loop.create_future()
                    loop.call_soon(fut.set_result, None)
                    await fut
                    latency.append(time.monotonic() - start)
                    await asyncio.sleep(0.001)

            rn = runner.Runner()
            rn.register("engine", beat, kind=runner.SERVICE, budget=2)
            rn.register("latency", turnaround, kind=runner.SERVICE, budget=2)
            rn.register(SECTION, page.body, kind=runner.SERVICE, budget=2)
            await rn.start()
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, wait_file, url_file)
                base = list(latency)
                latency.clear()
                await asyncio.get_running_loop().run_in_executor(
                    None, hammer, self.url_of(), 20)
                return base, list(gaps), list(latency)
            finally:
                await asyncio.wait_for(rn.stop(), timeout=10)

        base, gaps, latency = asyncio.run(scenario())
        self.assertTrue(gaps, "没采到节拍样本")
        self.assertTrue(latency, "压测期间没采到往返样本")
        # The **median**, not the maximum: this case also runs beside seven other
        # files (``-n 8``), where the whole process can be descheduled for ~100 ms
        # once - a sample no implementation avoids, and not a render on the loop.
        # A render moved onto the loop blocks the sampler itself, so nearly every
        # sample it records becomes one render long: the median moves to ~95 ms.
        typical = _pct(latency, 50)
        self.assertLess(typical, 0.05,
                        f"并发 20 个 GET / 期间循环往返中位 {typical * 1000:.1f}ms"
                        f"（最大 {max(latency) * 1000:.1f}ms，基线 "
                        f"{_pct(base or [0], 50) * 1000:.1f}ms）：渲染跑到事件"
                        f"循环上了（判据 8/11）")
        # Criterion-shaped second check: a blocked loop shows as ≥95 ms, not as
        # +50 %, because 15.6 ms quantisation already makes a 20 ms beat 16/32 ms.
        beat = _pct(gaps[-20:], 50)
        self.assertLess(beat, 0.095,
                        f"引擎节拍中位 {beat * 1000:.0f}ms，超过一次完整"
                        f"渲染的 95ms 量级：{sorted(gaps[-20:])}")


# ------------------------------------------------------------------ 12, 13
class TestNoNewDependency(unittest.TestCase):
    def test_pyproject_names_no_web_framework(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("fastapi", text)
        self.assertNotIn("uvicorn", text)

    def test_the_page_modules_import_no_aiohttp(self):
        for path in ROOT.glob("super_agent/workbench_ui*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("import aiohttp", text, path.name)
            self.assertNotIn("from aiohttp", text, path.name)

    def test_engine_py_did_not_grow(self):
        """``engine.py`` 4181 lines is the ceiling the ticket sets."""
        count = len((ROOT / "super_agent" / "engine.py").read_text(
            encoding="utf-8").splitlines())
        self.assertLessEqual(count, 4181, f"engine.py 长了：{count}")


def _loopback():
    from super_agent import workbench_ui_serve

    return workbench_ui_serve.LOOPBACK_HOSTS


def _pct(samples, pct: int) -> float:
    """The ``pct``-th percentile of ``samples`` (nearest-rank, 0.0 when empty)."""
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    rank = max(0, min(len(ordered) - 1,
                      int(round(pct / 100.0 * len(ordered))) - 1))
    return ordered[rank]


if __name__ == "__main__":
    unittest.main()
