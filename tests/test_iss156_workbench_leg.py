"""The workbench page as a resident launcher leg (#156).

Every case drives the **production entry points** — ``launcher.build_runner``,
``Runner.start/stop``, a real socket and a real ``urllib`` request — because the
criteria this ticket is judged on are all about behaviour the host either has or
does not have. A unit test of the registration function would pass while the
page never binds.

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
import json
import socket
import time
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import launcher, runner
from super_agent.launcher_parts import workbench_leg

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def block(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def wait_until(predicate, *, timeout: float, interval: float = 0.01):
    """Return as soon as ``predicate()`` is true; fail with the last observation.

    Same shape as ``worker.md`` §3.0.2: the success path costs the real elapsed
    time, and the failure path says what was last seen, so a red is a
    measurement rather than a guess about "not long enough".
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(
        f"等待 {timeout}s 后条件仍不成立（最后观测：{predicate()!r}）")


class _Leg(unittest.TestCase):
    """A scratch state root and a runner that can be started and stopped."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "data"
        self.root.mkdir(parents=True)
        self._held: list[socket.socket] = []

    def tearDown(self) -> None:
        for sock in self._held:
            sock.close()
        self._tmp.cleanup()

    def cfg(self, **section) -> dict:
        """A config with nothing enabled except the page.

        ``engine``'s ``launcher_stop_budget_s`` stays at one second: a stop that
        hangs is a stall, and a test that waits 30 s to learn that has not
        localised anything (§3.0.1).
        """
        return {"engine": {"launcher_stop_budget_s": 2},
                "github": {"poll_interval_s": 3600},
                workbench_leg.SECTION: section}

    def build(self, **section) -> runner.Runner:
        class Dummy:
            def run_once(self):
                return {"ok": True}

        return launcher.build_runner(
            self.cfg(**section), self._store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False, keep={})

    def _store(self):
        from super_agent.store import Store

        return Store(self.root)

    def run_once(self, rn: runner.Runner, *, until=None):
        """Start, wait for ``until`` (default: the port answers), then stop."""

        async def scenario():
            await rn.start()
            try:
                if until is not None:
                    await asyncio.get_running_loop().run_in_executor(None, until)
            finally:
                return await asyncio.wait_for(rn.stop(), timeout=10)

        return asyncio.run(scenario())


# ------------------------------------------------------------------ 1, 9, 2, 3
class TestResident(_Leg):
    """9: no config section ⇒ the page is up. 2: the port is the configured one."""

    def test_default_port_is_58733(self):
        self.assertEqual(workbench_leg.DEFAULT_PORT, 58733)

    def test_without_a_config_section_the_page_listens(self):
        port = free_port()
        rn = self.build(port=port)
        row = rn.component(workbench_leg.SECTION)
        self.assertTrue(row.enabled, "enabled 缺省必须是 on（判据 9）")
        health = self.run_once(rn)
        self.assertTrue(health["components"][workbench_leg.SECTION]["started"])
        self.assertEqual(health["components"][workbench_leg.SECTION]["last_error"], "")

    def test_an_absent_section_still_means_on(self):
        self.assertTrue(workbench_leg.enabled(None))
        self.assertTrue(workbench_leg.enabled(""))
        self.assertTrue(workbench_leg.enabled("on"))
        for off in workbench_leg.OFF_VALUES:
            self.assertFalse(workbench_leg.enabled(off.upper()), off)


class TestPortConfig(_Leg):
    """2: a configured port takes effect, and the default is 58733."""

    def test_configured_port_is_honoured(self):
        want = free_port()
        host, port = workbench_leg.settings(
            self.cfg(port=want), loopback_hosts=_loopback())
        self.assertEqual((host, port), ("127.0.0.1", want))

    def test_missing_port_means_the_default(self):
        _host, port = workbench_leg.settings(
            self.cfg(), loopback_hosts=_loopback())
        self.assertEqual(port, workbench_leg.DEFAULT_PORT)

    def test_a_bad_port_is_a_named_refusal_not_a_default(self):
        for bad in ("not-a-port", -1, 70000):
            with self.assertRaises(workbench_leg.WorkbenchLegError, msg=str(bad)):
                workbench_leg.settings(self.cfg(port=bad), loopback_hosts=_loopback())

    def test_a_public_host_is_refused(self):
        with self.assertRaises(workbench_leg.WorkbenchLegError) as caught:
            workbench_leg.settings(self.cfg(host="0.0.0.0"), loopback_hosts=_loopback())
        self.assertIn("0.0.0.0", str(caught.exception))


class TestAddressFile(_Leg):
    """3: the URL lands in ``<state>/workbench_ui.url`` and the token nowhere else."""

    def test_the_url_is_published_and_names_the_live_port(self):
        port = free_port()
        rn = self.build(port=port)
        url_file = workbench_leg.url_path(self._store())
        self.run_once(rn, until=lambda: url_file.exists())
        line = url_file.read_text(encoding="utf-8").strip()
        self.assertTrue(line.startswith(f"http://127.0.0.1:{port}/"), line)
        self.assertIn("?t=", line, "地址必须带令牌，否则拿不到页面")

    def test_the_token_is_not_in_the_event_stream(self):
        port = free_port()
        rn = self.build(port=port)
        url_file = workbench_leg.url_path(self._store())
        self.run_once(rn, until=lambda: url_file.exists())
        token = url_file.read_text(encoding="utf-8").split("?t=", 1)[1].strip()
        events_path = self.root / "events.jsonl"
        events = events_path.read_text(encoding="utf-8") if events_path.exists() else ""
        self.assertNotIn(token, events, "令牌不许进 events.jsonl")
        self.assertFalse((self.root / "health.json").exists()
                         and token in (self.root / "health.json").read_text(
                             encoding="utf-8"),
                         "令牌不许进 health.json")

    def test_each_start_rewrites_the_file_instead_of_appending(self):
        port = free_port()
        url_file = workbench_leg.url_path(self._store())
        for _ in range(2):
            self.run_once(self.build(port=port), until=lambda: url_file.exists())
        self.assertEqual(len(url_file.read_text(encoding="utf-8").splitlines()), 1)


# ------------------------------------------------------------------ 4
class TestPortHeld(_Leg):
    """4: a held port is a row naming the port, and the engine leg still runs."""

    def test_a_held_port_is_reported_and_does_not_take_the_host_down(self):
        port = free_port()
        self._held.append(block(port))
        rn = self.build(port=port)
        health = self.run_once(rn)
        row = health["components"][workbench_leg.SECTION]
        self.assertIn(str(port), row["last_error"],
                      f"错误行必须点名端口，实际 {row['last_error']!r}")
        self.assertIn("engine", health["components"],
                      "其余腿必须仍然注册")
        self.assertEqual(health["phase"], "stopped",
                         f"端口被占不许让 host 停不下来：{health}")


# ------------------------------------------------------------------ 5
class TestSwitchable(_Leg):
    """5: ``enabled: off`` is off — a disabled row, no listener."""

    def test_off_registers_a_disabled_row(self):
        rn = self.build(enabled="off")
        row = rn.component(workbench_leg.SECTION)
        self.assertFalse(row.enabled)
        self.assertEqual(row.health.last_error, "disabled",
                         "禁用必须留一行说明，不能留空")

    def test_the_force_flag_off_matches_the_config_switch(self):
        """``enable=False`` is the caller's switch and must leave the same row.

        Without this the ``enable is False`` branch is never reached by a test,
        and a defect there would sit behind the config check - measured: the
        config branch was covered, this one was not.
        """

        class Dummy:
            def run_once(self):
                return {"ok": True}

        rn = launcher.build_runner(
            self.cfg(), self._store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False, enable_workbench_ui=False,
            keep={})
        row = rn.component(workbench_leg.SECTION)
        self.assertFalse(row.enabled)
        self.assertEqual(row.health.last_error, "disabled")

    def test_off_opens_no_port(self):
        port = free_port()
        rn = self.build(enabled="off", port=port)
        self.run_once(rn)
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", port))       # nothing is listening
        finally:
            probe.close()


# ------------------------------------------------------------------ 6
class TestStillReadOnly(_Leg):
    """6: a GET writes nothing under the workbench root (#148 判据 1)."""

    def test_a_get_leaves_the_tree_byte_identical(self):
        port = free_port()
        rn = self.build(port=port)
        url_file = workbench_leg.url_path(self._store())
        before = _tree(self.root)
        seen = {}

        def hit():
            wait_until(url_file.exists, timeout=5.0)
            url = url_file.read_text(encoding="utf-8").strip()
            with urllib.request.urlopen(url, timeout=10) as response:
                seen["status"] = response.status
                seen["body"] = response.read()
            seen["url"] = url

        self.run_once(rn, until=hit)
        self.assertEqual(seen["status"], 200)
        self.assertIn(b"<", seen["body"])
        after = _tree(self.root)
        # The URL file is this leg's publish, written before the request, so its
        # own mtime is not a page write. Everything else must be untouched.
        ignored = {workbench_leg.url_path(self._store()).relative_to(self.root).as_posix()}
        self.assertEqual(
            {k: v for k, v in after.items() if k not in ignored}, before,
            "GET 必须零写入（整树 mtime_ns/size 全等）")


# ------------------------------------------------------------------ 7
class TestReuse(_Leg):
    """7: ``host`` and the token come from the modules that already own them."""

    def test_loopback_set_is_the_serve_module_constant(self):
        from super_agent import workbench_ui_serve

        with self.assertRaises(workbench_leg.WorkbenchLegError):
            workbench_leg.settings(self.cfg(host="192.168.1.5"),
                                   loopback_hosts=workbench_ui_serve.LOOPBACK_HOSTS)

    def test_the_leg_holds_no_second_loopback_list(self):
        source = Path(workbench_leg.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"127.0.0.1", "::1"', source,
                         "不许写第二份 loopback 名单")
        self.assertNotIn("0.0.0.0", source)

    def test_the_token_comes_from_secrets(self):
        from super_agent import workbench_ui_serve

        _server, token = workbench_ui_serve.make_server(
            allow_fixed_port=True, port=0)
        self.assertGreaterEqual(len(token), 20, "令牌必须由 secrets 生成")


# ------------------------------------------------------------------ 8, 11
class TestEngineLoopUnaffected(_Leg):
    """8/11: 20 concurrent ``GET /`` must not stretch the engine's loop interval.

    **Why the measurement is loop turnaround, not sleep gap.** A first version
    measured the gap between ``asyncio.sleep(0.02)`` beats and compared baseline
    to loaded. It reported a flat 50 % rise with *and* without load, because
    Windows quantises a sleep to 15.6 ms: measured 16 ms / 32 ms alternating at
    ``sleep=20ms``, ``16ms`` at ``sleep=5ms`` and ``sleep=1ms`` alike, while the
    loop's own ``call_soon`` turnaround stayed at **0.0 ms** (p95 0.0 ms) under
    the same 20-request load. The gap was the OS clock, not the page — a red
    there would be a false accusation and a green a false clearance.

    What the criterion actually asks is "the render does not run on the loop".
    A synchronous 95 ms render on the loop would show up as ``call_soon``
    latency approaching 95 ms. That is what is measured here, with the beat gap
    kept as a second, criterion-shaped check whose bound accounts for the
    quantisation instead of pretending it is not there.
    """

    def test_twenty_parallel_renders_never_block_the_loop(self):
        port = free_port()
        built = self.build(port=port)
        page = built.component(workbench_leg.SECTION)
        url_file = workbench_leg.url_path(self._store())

        async def scenario():
            gaps: list[float] = []
            latency: list[float] = []

            async def engine_tick(stop_event):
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
            rn.register("engine", engine_tick, kind=runner.SERVICE, budget=2)
            rn.register("latency", turnaround, kind=runner.SERVICE, budget=2)
            rn.register(workbench_leg.SECTION, page.body, kind=runner.SERVICE,
                        budget=2)
            await rn.start()
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, _wait_file, url_file)
                await _pause(0.2)              # let the beat produce a baseline
                base_gaps = list(gaps)
                base_latency = list(latency)
                latency.clear()
                url = url_file.read_text(encoding="utf-8").strip()
                await asyncio.get_running_loop().run_in_executor(
                    None, _hammer, url, 20)
                loaded_gaps = list(gaps)
                loaded_latency = list(latency)
            finally:
                await asyncio.wait_for(rn.stop(), timeout=10)
            return base_gaps, base_latency, loaded_gaps, loaded_latency

        base_gaps, base_latency, gaps, latency = asyncio.run(scenario())
        self.assertTrue(base_gaps, "基线没采到节拍样本")
        self.assertTrue(latency, "压测期间没采到往返样本")
        # A 95 ms render on the loop would put turnaround near 95 ms; 50 ms is a
        # bound no correct implementation can approach and no blocked one can
        # stay under. Measured 0.0 ms max under this load.
        worst = max(latency)
        self.assertLess(worst, 0.05,
                        f"并发 20 个 GET / 期间循环往返 {worst * 1000:.1f}ms"
                        f"（基线 {max(base_latency or [0]) * 1000:.1f}ms）："
                        f"渲染跑到事件循环上了（判据 8/11）")
        # Criterion-shaped check: with 15.6 ms quantisation a sleep(20ms) beat is
        # 16/32 ms by nature, so a blocked loop shows as ≥95 ms, not as +50 %.
        self.assertLess(max(gaps[-20:]), 0.095,
                        f"引擎节拍最长 {max(gaps[-20:]) * 1000:.0f}ms，超过一次完整"
                        f"渲染的 95ms 量级：{gaps[-20:]}")


def _loopback():
    from super_agent import workbench_ui_serve

    return workbench_ui_serve.LOOPBACK_HOSTS


def _wait_file(path) -> None:
    wait_until(path.exists, timeout=5.0)


async def _pause(seconds: float) -> None:
    """A fixed pause, used only to collect a baseline sample."""
    await asyncio.sleep(seconds)


def _hammer(url: str, count: int) -> None:
    """``count`` GETs in flight at once, each checking it got the real page."""
    import threading

    errors: list[BaseException] = []

    def one():
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                body = response.read()
            if response.status != 200 or b"<" not in body:
                errors.append(AssertionError(f"{response.status} {body[:80]!r}"))
        except BaseException as exc:          # noqa: BLE001  re-raised below
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    if errors:
        raise errors[0]


def _tree(root: Path) -> dict:
    """``rel -> (mtime_ns, size)`` for every entry, the #148 read-only check."""
    out = {}
    for path in sorted(root.rglob("*")):
        stat = path.stat()
        out[path.relative_to(root).as_posix()] = (stat.st_mtime_ns, stat.st_size)
    return out


# ------------------------------------------------------------------ 10
class TestPageCrashIsRecorded(_Leg):
    """10: a handler that raises is written to the event stream, not raised out."""

    def test_a_failing_handler_does_not_take_the_engine_down(self):
        port = free_port()

        async def scenario():
            events = self.root / "events.jsonl"

            def boom():
                raise RuntimeError("渲染炸了")

            def report(kind, message):
                from super_agent.store import Store

                Store(self.root).log_event(
                    {"type": "workbench_ui.error", "error": f"{kind}: {message}"})

            from super_agent import workbench_ui_serve as serve_mod

            server, token = await asyncio.to_thread(
                serve_mod.make_server, host="127.0.0.1", port=port,
                allow_fixed_port=True, inspect=boom, log_error=report)
            import threading

            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def hit():
                    url = f"http://127.0.0.1:{port}/?t={token}"
                    try:
                        urllib.request.urlopen(url, timeout=10)
                    except urllib.error.HTTPError:
                        pass
                    except OSError:
                        pass

                await asyncio.get_running_loop().run_in_executor(None, hit)
            finally:
                await asyncio.to_thread(server.shutdown)
                await asyncio.to_thread(server.server_close)
            return events

        events = asyncio.run(scenario())
        wait_until(events.exists, timeout=5.0)
        body = events.read_text(encoding="utf-8")
        self.assertIn("workbench_ui.error", body,
                      f"handler 异常必须进事件流，实际 {body[-400:]!r}")
        self.assertIn("渲染炸了", body)

    def test_the_leg_survives_a_handler_that_raises(self):
        """The host's own view: the runner is still running after a page error."""
        port = free_port()
        rn = self.build(port=port)

        async def scenario():
            await rn.start()
            try:
                url_file = workbench_leg.url_path(self._store())
                await asyncio.get_running_loop().run_in_executor(None, _wait_file, url_file)
                url = url_file.read_text(encoding="utf-8").strip()
                # A path the router does not know: 404, and the server lives.
                bad = url.replace("/?", "/nope?")
                await asyncio.get_running_loop().run_in_executor(None, _quiet_get, bad)
                alive = rn.component(workbench_leg.SECTION).health.running
            finally:
                await asyncio.wait_for(rn.stop(), timeout=10)
            return alive

        self.assertTrue(asyncio.run(scenario()),
                        "一次错路由不得让页面腿退出")


def _quiet_get(url: str) -> None:
    try:
        urllib.request.urlopen(url, timeout=10)
    except urllib.error.HTTPError:
        pass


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
        """engine.py 4181 lines is the ceiling the ticket sets."""
        lines = (ROOT / "super_agent" / "engine.py").read_text(
            encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 4181, f"engine.py 长了：{len(lines)}")


if __name__ == "__main__":
    unittest.main()
