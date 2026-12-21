"""P5 S1: the headless project-process whitelist, and the zero-bind criterion.

A project process in the fleet is a **client** of the shared daemon: it runs
Engine＋C2 and nothing that listens. This file pins that as an assembled
property, not as a comment:

1. ``run --headless`` parses; the whitelist is forced on regardless of what the
   caller passed, so "one more argument" cannot re-open a listener;
2. a configuration that asks for a project port is **refused** with the key in
   the message and a non-zero exit, before the lock or any bind happens;
3. the assembled set has **no enabled leg that binds a socket** - measured by
   recording real ``socket.bind`` calls across a short start, and by naming the
   exact enabled set (``engine``＋``decide_watch``);
4. the engine leg is the real ``Engine.run_once``, not a placeholder - a shell
   with a disabled engine would also pass a "no listener" check;
5. ``bus.port`` is not refused: connecting to the shared daemon is the client's
   job, and confusing it with a bind would make headless mode unusable;
6. without ``--headless`` nothing changes.

Run: ``python -m pytest tests/test_p5_s1_headless_assembly.py -q``
"""
from __future__ import annotations

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path

from super_agent import launcher, launcher_cli
from super_agent.launcher_parts import c2
from super_agent.store import Store

HEADLESS_LEGS = ("wss", "at", "reporter", "readapi", "workbench_ui")


class _Bus:
    """A shared-daemon client stand-in: health and one event get, nothing on disk."""

    PORT = 58800

    def bus_get(self, path, timeout=0, port=0):
        return {"events": [], "next_seq": 1, "seq": 0, "oldest_seq": 0,
                "boot_id": "b1"}

    def bus_post(self, path, body, port=0):
        return {"ok": True}

    def bus_health(self, port=0):
        return {"boot_id": "b1", "seq": 0}

    def guardian_thresholds(self):
        return {"decide_watch": ("heartbeat/decide.json", 900.0, "主循环"),
                "delivery_watch": ("heartbeat/delivery.json", 900.0, "收单哨"),
                "supervisor_notice": ("heartbeat/supervisor_notice.json",
                                      900.0, "投递哨")}


class _Engine:
    """The engine leg's body: a real callable, so "enabled" is not vacuous."""

    def __init__(self) -> None:
        self.calls = 0

    def run_once(self):
        self.calls += 1
        return {"ok": True}


def _free_port() -> int:
    """A kernel-chosen free port. The listening legs must not fight 58731 etc."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cfg(extra: dict | None = None) -> dict:
    from super_agent import config

    return config.load(None, {"github": {"source": "none"}, **(extra or {})})


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="p5s1_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "data"
        self.state.mkdir(parents=True)
        self.store = Store(self.state)

    def build(self, *, cfg=None, bus=None, **kwargs) -> object:
        cfg = cfg or _cfg()
        bus = bus if bus is not None else _Bus()
        return launcher.build_runner(cfg, self.store, engine=_Engine(), bus=bus,
                                     keep={}, **kwargs)


class TestTheFlagAndTheWhitelist(_Base):
    def test_headless_and_project_parse_on_run(self):
        parser = launcher.build_parser()
        args = parser.parse_args(["run", "--headless", "--project", "alpha"])
        self.assertTrue(args.headless)
        self.assertEqual(args.project, "alpha")
        self.assertFalse(parser.parse_args(["run"]).headless)

    def test_headless_forces_every_listening_leg_off(self):
        """Even a caller asking for all five gets none: the whitelist owns it."""
        rn = self.build(headless=True, enable_wss=True, enable_at=True,
                        enable_reporter=True, enable_readapi=True,
                        enable_workbench_ui=True)
        for name in HEADLESS_LEGS:
            row = rn.component(name).health.as_dict()
            self.assertFalse(row["enabled"], f"{name} 在 headless 下仍然启用")
            self.assertTrue(row["last_error"], f"{name} 关了却没说原因")

    def test_the_enabled_set_is_exactly_engine_and_c2(self):
        rn = self.build(headless=True)
        enabled = [name for name in rn.names()
                   if rn.component(name).health.enabled]
        self.assertEqual(enabled, ["engine", "decide_watch"])
        self.assertEqual(rn.component("decide_watch").kind, "thread")

    def test_the_engine_leg_is_the_real_round(self):
        """A disabled engine would also satisfy "no listener"; this is the guard."""
        engine = _Engine()
        rn = launcher.build_runner(_cfg(), self.store, engine=engine,
                                   bus=_Bus(), keep={}, headless=True)
        body = rn.component("engine").body
        self.assertEqual(getattr(body, "__self__", None), engine)
        self.assertEqual(body(), {"ok": True})
        self.assertEqual(engine.calls, 1, "engine 轮次不是真实 run_once")

    def test_c2_gets_the_shared_bus_and_the_project_owner(self):
        rn = self.build(headless=True, project_key="alpha")
        with self.subTest("the leg carries both"):
            # The row is enabled only because the injected bus assembled; read
            # the leg back through a spy on the class attribute instead.
            self.assertTrue(rn.component("decide_watch").health.enabled)
        seen = {}
        original = c2.C2Leg.__init__

        def spy(self, cfg, store, **kwargs):
            seen.update(kwargs)
            original(self, cfg, store, **kwargs)

        c2.C2Leg.__init__ = spy
        try:
            self.build(headless=True, project_key="alpha")
        finally:
            c2.C2Leg.__init__ = original
        self.assertTrue(seen.get("headless"))
        self.assertEqual(seen.get("owner"), "alpha")
        self.assertIsNotNone(seen.get("bus"))


class TestPortRequestsAreRefused(unittest.TestCase):
    def refusals(self, extra: dict, *, force_wss: bool = False) -> list[str]:
        return launcher_cli.headless_refusals(_cfg(extra), force_wss=force_wss)

    def test_a_default_config_asks_for_no_port(self):
        self.assertEqual(self.refusals({}), [])

    def test_readapi_section_is_refused_by_key(self):
        problems = self.refusals({"readapi": {"port": 59001}})
        self.assertEqual(len(problems), 1)
        self.assertIn("readapi.port=59001", problems[0])

    def test_workbench_ui_section_is_refused_by_key(self):
        problems = self.refusals({"workbench_ui": {"port": 59002}})
        self.assertEqual(len(problems), 1)
        self.assertIn("workbench_ui.port=59002", problems[0])

    def test_a_leg_switched_off_is_not_a_request(self):
        self.assertEqual(self.refusals({"readapi": {"enabled": "off",
                                                    "port": 59001}}), [])
        self.assertEqual(self.refusals({"workbench_ui": {"enabled": "false",
                                                         "port": 59002}}), [])

    def test_a_changed_at_port_is_refused(self):
        problems = self.refusals({"engine": {"at_question_port": 59003}})
        self.assertEqual(len(problems), 1)
        self.assertIn("engine.at_question_port=59003", problems[0])

    def test_at_service_off_does_not_refuse_the_default_port(self):
        self.assertEqual(self.refusals({"engine": {"at_service": "off"}}), [])

    def test_force_wss_is_refused_by_name(self):
        problems = self.refusals({}, force_wss=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("--wss", problems[0])

    def test_the_bus_port_is_a_client_address_not_a_bind(self):
        self.assertEqual(self.refusals({"bus": {"port": 61234}}), [])


class TestCmdRunRefusesBeforeItBinds(_Base):
    """The refusal must be the only thing the start produced."""

    def run_headless(self, cfg_path: Path):
        argv = ["--state-dir", str(self.state), "--config", str(cfg_path),
                "--source", "none", "run", "--headless"]
        return launcher.cmd_run(launcher.build_parser().parse_args(argv))

    def write_cfg(self, extra: dict) -> Path:
        import json

        path = self.root / "engine.json"
        path.write_text(json.dumps(extra), encoding="utf-8")
        return path

    def test_a_port_request_exits_nonzero_and_names_the_key(self):
        import contextlib
        import io

        cfg_path = self.write_cfg({"readapi": {"port": 59011}})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = self.run_headless(cfg_path)
        self.assertEqual(rc, 2)
        self.assertIn("readapi.port=59011", err.getvalue())
        self.assertFalse((self.state / "engine.pid").exists(),
                         "拒绝必须发生在取锁之前")

    def test_force_wss_exits_nonzero(self):
        argv = ["--state-dir", str(self.state), "--source", "none",
                "run", "--headless", "--wss"]
        self.assertEqual(
            launcher.cmd_run(launcher.build_parser().parse_args(argv)), 2)


class TestZeroBindsOnStart(_Base):
    def test_a_headless_start_binds_no_socket(self):
        """The criterion in the card: count real ``bind`` calls, not keywords.

        The recorder is installed **inside** the running loop, past the point
        where asyncio creates its own self-pipe (that self-pipe is a
        ``socketpair`` over loopback on Windows, measured, and it belongs to the
        loop, not to any component).
        """
        rn = self.build(headless=True)
        original = socket.socket.bind
        binds: list = []

        def record(self, address):
            binds.append(address)
            return original(self, address)

        async def run_briefly():
            socket.socket.bind = record
            try:
                await rn.start()
                await asyncio.sleep(0.15)
                await rn.stop()
            finally:
                socket.socket.bind = original

        asyncio.run(run_briefly())
        self.assertEqual(binds, [], f"headless 进程绑定了端口：{binds}")
        self.assertGreater(rn.component("engine").health.runs, 0,
                           "engine 没有真跑过：空壳也能「零绑定」")

    def test_without_headless_the_listening_legs_are_still_assembled(self):
        """Non-headless behaviour is unchanged: the legs exist, enabled by default."""
        rn = self.build()                       # enable_* left None
        self.assertTrue(rn.component("workbench_ui").health.enabled,
                        "非 headless 默认应当常驻页面 (#156)")
        self.assertTrue(rn.component("readapi").health.enabled)
        self.assertTrue(rn.component("at").health.enabled,
                        "at_service 默认 on")

    def test_the_same_recorder_sees_binds_when_headless_is_off(self):
        """Counter-example: the zero-bind case must be able to go red.

        Without this, "no binds" could also mean "the recorder never ran". The
        three loopback legs are started here **without** ``--headless`` and the
        recorder must see their binds. ``wss`` stays off so the global
        ``wss_bus`` boundary is not reconfigured by a test.
        """
        rn = self.build(enable_wss=False, enable_at=True, enable_readapi=True,
                        enable_workbench_ui=True, enable_reporter=False,
                        cfg=_cfg({
                            "engine": {"at_question_port": _free_port()},
                            "readapi": {"port": _free_port()},
                            "workbench_ui": {"port": _free_port()},
                        }))
        original = socket.socket.bind
        binds: list = []

        def record(self, address):
            binds.append(address)
            return original(self, address)

        async def run_briefly():
            socket.socket.bind = record
            try:
                await rn.start()
                await asyncio.sleep(0.3)
                await rn.stop()
            finally:
                socket.socket.bind = original

        asyncio.run(run_briefly())
        self.assertTrue(binds, "没有记录到任何 bind ⇒ 上面的零绑定用例没有判别力")


class TestHeadlessWithoutABusIsReported(_Base):
    def test_a_missing_bus_disables_c2_with_the_reason(self):
        """``build_runner`` must not crash: it registers a row that says why."""
        rn = launcher.build_runner(_cfg(), self.store, engine=_Engine(),
                                   bus=None, keep={}, headless=True)
        row = rn.component("decide_watch").health.as_dict()
        self.assertFalse(row["enabled"])
        self.assertIn("headless", row["last_error"])


if __name__ == "__main__":
    unittest.main()


class TestCmdRunEndToEnd(_Base):
    """The whole production path, short-circuited only at the serve call."""

    def test_cmd_run_headless_builds_engine_only_and_releases_the_lock(self):

        from super_agent import launcher as launcher_mod

        seen = {}
        original_build = launcher_mod.build_runner

        def spy(*args, **kwargs):
            seen.update(kwargs)
            return original_build(*args, **kwargs)

        async def fake_serve(rn):
            seen["components"] = rn.names()
            seen["enabled"] = [n for n in rn.names() if rn.component(n).enabled]
            return {"phase": "stopped", "components": {}}

        launcher_mod.build_runner = spy
        launcher_mod._serve_with_signals = fake_serve
        try:
            argv = ["--state-dir", str(self.state), "--source", "none",
                    "run", "--headless", "--project", "alpha"]
            rc = launcher_mod.cmd_run(launcher_mod.build_parser().parse_args(argv))
        finally:
            launcher_mod.build_runner = original_build
        self.assertEqual(rc, 0)
        self.assertTrue(seen.get("headless"))
        self.assertEqual(seen.get("project_key"), "alpha")
        from super_agent.bus_client import BusClient

        self.assertIsInstance(seen.get("bus"), BusClient,
                              "headless 必须注入共享 daemon 的客户端")
        self.assertEqual(seen.get("bus").port, 58800)
        self.assertEqual(seen.get("enabled"), ["engine", "decide_watch"])
        self.assertFalse((self.state / "engine.pid").exists(),
                         "干净退出后锁必须释放")


if __name__ == "__main__":
    unittest.main()
