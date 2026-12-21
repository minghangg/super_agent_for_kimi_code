"""P5-2: the fleet's single login entry, its exclusivity, and idempotency.

The invariant is "the OS registers the **controller** only, never a project
process". This file pins:

1. exactly one spec, named ``FleetController``, running
   ``python -m super_agent.fleet_cli ... serve``;
2. registering is **refused** while any legacy single-project entry exists, and
   refused when a store cannot be read (exclusivity cannot be proven);
3. repeated registration leaves one entry (startup compares content, cron
   upserts by marker);
4. removal touches the fleet entry only;
5. ``serve`` takes the controller lock, refuses a second controller, renews
   leases, and stops on its own stop event.

No real system autostart is touched: the startup folder, systemd unit dir and
crontab are all injected, and the host is a literal ``Host``.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import fleet_autostart, fleet_cli, fleet_lease, fleet_serve
from super_agent.autostart_backend import Host
from super_agent.project_spec import ProjectSpec

WIN = Host(on_windows=True, has_systemd=False)
POSIX = Host(on_windows=False, has_systemd=True)
# Two cases below count real entry files; the startup/.vbs backend refuses on
# POSIX (rc=10 is its correct answer there), so each picks the local backend.
LOCAL = WIN if sys.platform == "win32" else POSIX


def _entry_file(host: Host, startup: Path, units: Path) -> Path:
    if host.on_windows:
        return startup / "FleetController.vbs"
    return units / "FleetController.service"


def _spec(key: str, root: Path) -> ProjectSpec:
    return ProjectSpec(key=key, repo=f"owner/{key}", cwd=root / key,
                       rules_root=None, credential_ref="")


class _Base(unittest.TestCase):
    """The Startup folder is the module's global; point it at a temp dir once."""

    def setUp(self) -> None:
        from super_agent import autostart_startup

        self._saved_startup_dir = autostart_startup.startup_dir
        self.addCleanup(setattr, autostart_startup, "startup_dir",
                        self._saved_startup_dir)
        tmp = TemporaryDirectory(prefix="p5auto_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.specs = self.root / "specs.json"
        self.specs.write_text(json.dumps({}), encoding="utf-8")
        self.control = self.root / "control"
        self.startup = self.root / "Startup"
        self.startup.mkdir()
        # ``Spec.startup_file`` resolves through this module-level function, so
        # overriding it is what keeps the real login folder untouched.
        autostart_startup.startup_dir = lambda: self.startup
        self.units = self.root / "units"
        self.units.mkdir()
        self.crontab_text = ""

    def crontab(self) -> str:
        return self.crontab_text

    def install(self, **kwargs) -> int:
        kwargs.setdefault("host", WIN)
        kwargs.setdefault("startup_dir", self.startup)
        kwargs.setdefault("unit_dir", self.units)
        kwargs.setdefault("crontab", self.crontab)
        kwargs.setdefault("systemctl", self._systemctl)
        kwargs.setdefault("windowless", lambda: ("pythonw.exe", ""))
        return fleet_autostart.install(self.specs, self.control, **kwargs)

    @staticmethod
    def _systemctl(*args: str):
        """Fake ``systemctl --user`` answering the read-back verbs."""
        verb = args[0] if args else ""
        if verb in ("is-enabled", "is-active"):
            return 0, "enabled" if verb == "is-enabled" else "active", ""
        if verb == "show":
            return 0, "UnitFileState=enabled\nActiveState=active", ""
        return 0, "", ""


class TestOneSpecOnly(_Base):
    def test_the_spec_is_the_controller_and_nothing_else(self):
        spec = fleet_autostart.spec_for(self.specs, self.control)
        self.assertEqual(spec.name, "FleetController")
        self.assertEqual(spec.module, "super_agent.fleet_cli")
        self.assertEqual(spec.args[-1], "serve")
        self.assertIn("--specs", spec.args)
        self.assertIn("--control-root", spec.args)
        self.assertEqual(spec.entry_words(), ["-m", "super_agent.fleet_cli"])

    def test_an_absent_specs_file_is_refused(self):
        with self.assertRaises(ValueError):
            fleet_autostart.spec_for(self.root / "nope.json", self.control)

    def test_no_project_appears_in_the_entry(self):
        """The entry names no project key: per-project entries are the defect."""
        text = fleet_autostart.spec_for(self.specs, self.control).command_line()
        self.assertNotIn("projects/", text)
        self.assertNotIn("--project", text)


class TestExclusiveRegistration(_Base):
    def test_a_clean_host_installs_exactly_one_entry(self):
        self.assertEqual(self.install(host=LOCAL), 0)
        self.assertEqual(len(fleet_autostart.fleet_entries(
            host=LOCAL, startup_dir=self.startup, unit_dir=self.units,
            crontab=self.crontab)), 1)
        self.assertTrue(_entry_file(LOCAL, self.startup, self.units).exists())

    def test_a_legacy_entry_is_refused_by_name(self):
        legacy = self.startup / "DecisionWatch.vbs"
        legacy.write_text("x", encoding="utf-8")
        self.assertEqual(self.install(host=WIN), fleet_autostart.EXIT_CONFLICT)
        self.assertFalse((self.startup / "FleetController.vbs").exists(),
                         "冲突时仍然注册了 fleet 条目")
        found, unchecked = fleet_autostart.legacy_entries(
            host=WIN, startup_dir=self.startup)
        self.assertIn("DecisionWatch", found[0])
        self.assertEqual(unchecked, [])

    def test_an_unreadable_store_refuses(self):
        def explode():
            raise OSError("crontab is not readable")

        rc = fleet_autostart.install(
            self.specs, self.control, host=POSIX, startup_dir=self.startup,
            unit_dir=self.units, crontab=explode,
            windowless=lambda: ("pythonw.exe", ""))
        self.assertEqual(rc, fleet_autostart.EXIT_CONFLICT)

    def test_a_scheduled_backend_is_refused(self):
        self.assertEqual(self.install(host=WIN, backend="scheduled"),
                         fleet_autostart.EXIT_INPUT)

    def test_only_the_hosts_own_stores_are_consulted(self):
        self.assertEqual(fleet_autostart.host_stores(WIN), ("startup",))
        self.assertEqual(fleet_autostart.host_stores(POSIX), ("systemd", "cron"))

    def test_registering_twice_leaves_one_entry(self):
        target = _entry_file(LOCAL, self.startup, self.units)
        self.assertEqual(self.install(host=LOCAL), 0)
        first = target.read_bytes()
        self.assertEqual(self.install(host=LOCAL), 0)
        second = target.read_bytes()
        self.assertEqual(first, second, "重复注册改写了文件内容")
        self.assertEqual(len(fleet_autostart.fleet_entries(
            host=LOCAL, startup_dir=self.startup, unit_dir=self.units,
            crontab=self.crontab)), 1)

    def test_a_dry_run_writes_nothing(self):
        self.assertEqual(self.install(host=WIN, dry_run=True), 0)
        self.assertFalse((self.startup / "FleetController.vbs").exists())

    def test_remove_deletes_only_the_fleet_entry(self):
        self.install(host=WIN)
        other = self.startup / "KimiMonitor.vbs"
        other.write_text("keep", encoding="utf-8")
        self.assertEqual(
            fleet_autostart.remove(host=WIN, startup_dir=self.startup), 0)
        self.assertFalse((self.startup / "FleetController.vbs").exists())
        self.assertTrue(other.is_file(), "卸载误删了别人的条目")

    def test_remove_is_idempotent(self):
        self.assertEqual(
            fleet_autostart.remove(host=WIN, startup_dir=self.startup), 0)

    def test_cron_install_is_idempotent_by_marker(self):
        """Two installs leave one ``@reboot`` line, matched by the marker."""
        calls = {"text": ""}

        def read():
            return calls["text"]

        def write(text):
            calls["text"] = text

        posix = Host(on_windows=False, has_systemd=False)
        for _ in range(2):
            self.assertEqual(
                fleet_autostart.install(self.specs, self.control, host=posix,
                                        crontab=(read, write),
                                        unit_dir=self.units,
                                        startup_dir=self.startup), 0)
        lines = [ln for ln in calls["text"].splitlines() if "FleetController" in ln]
        self.assertEqual(len(lines), 1, calls["text"])

    def test_a_reader_only_cron_injection_is_refused(self):
        """A lone reader would leave the real crontab as the writer."""
        with TemporaryDirectory() as tmp:
            specs = Path(tmp) / "specs.json"
            specs.write_text("{}", encoding="utf-8")
            rc = fleet_autostart.install(
                specs, Path(tmp) / "c", host=Host(False, False),
                crontab=lambda: "", unit_dir=self.units,
                startup_dir=self.startup)
        self.assertEqual(rc, fleet_autostart.EXIT_INPUT)


class TestServeLoop(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="p5serve_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "alpha").mkdir()
        self.controller = _Controller(self.root)

    def test_a_fresh_project_is_started_and_its_lease_renewed(self):
        controller = self.controller.after_start()
        first = fleet_lease.read(controller.runtime_root("alpha"))
        report = fleet_serve.tick(controller)
        self.assertEqual(report["alpha"], "renewed")
        second = fleet_lease.read(controller.runtime_root("alpha"))
        self.assertGreater(second["ts"], first["ts"], "续约没有推进心跳时间戳")

    def test_a_second_controller_is_refused(self):
        bogus = self.controller.control_root / "fleet_controller.pid"
        bogus.parent.mkdir(parents=True, exist_ok=True)
        bogus.write_text(json.dumps({"pid": 1, "cmdline_hash": "h"}),
                         encoding="utf-8")
        from unittest import mock

        with mock.patch("super_agent.pidlock.PidLock.is_stale",
                        lambda self, info=None: False):
            rc = fleet_serve.serve(_NoStartController(self.root),
                                   stop_event=threading.Event())
        self.assertEqual(rc, fleet_serve.EXIT_CONTROLLER_BUSY)

    def test_the_loop_renews_then_stops_on_its_event(self):
        events: list[dict] = []
        stop = threading.Event()
        ticks: list[int] = []
        original = fleet_serve.tick

        def counting(controller):
            ticks.append(1)
            stop.set()                     # one cycle, then the signal
            return original(controller)

        fleet_serve.tick = counting
        try:
            rc = fleet_serve.serve(_StartingController(self.root),
                                   stop_event=stop, heartbeat_s=0.01,
                                   log=events.append)
        finally:
            fleet_serve.tick = original
        self.assertEqual(rc, 0)
        self.assertEqual(len(ticks), 1)
        kinds = [row["type"] for row in events]
        self.assertIn("fleet.serve.started", kinds)
        self.assertIn("fleet.serve.stopped", kinds)
        self.assertFalse((self.root / "control" / "fleet_controller.pid").exists(),
                         "退出后控制器锁没有释放")

    def test_a_non_adoptable_project_is_reported_not_renewed(self):
        self.controller.after_start()
        fleet_lease.revoke(self.controller.runtime_root("alpha"))
        self.assertEqual(fleet_serve.tick(self.controller)["alpha"], "revoked")


class _BaseController:
    class _Dummy:
        def run_once(self):
            return {"ok": True}

    def __init__(self, root: Path) -> None:
        from super_agent import fleet_controller

        self.control_root = root / "control"
        spec = ProjectSpec(key="alpha", repo="owner/alpha", cwd=root / "alpha",
                           rules_root=None, credential_ref="")
        self._inner = fleet_controller.FleetController(
            self.control_root, {"alpha": spec},
            alive=lambda _pid: True, cmdline_ok=lambda _pid, _h: True, now=time.time)
        self._inner._spawn = _Proc
        self._inner._await_identity = lambda key, root, pid: {
            "project_key": key, "pid": pid, "cmdline_hash": "h",
            "generation": self._inner.generation, "ttl_s": 600.0}

    def runtime_root(self, key):
        return self._inner.runtime_root(key)

    def controller_lock(self):
        return self._inner.controller_lock()

    @property
    def specs(self):
        return self._inner.specs

    @property
    def generation(self):
        return self._inner.generation


class _Controller(_BaseController):
    def after_start(self):
        self._inner.start("alpha")
        return self._inner

    def assess(self, key):
        return self._inner.assess(key)


class _StartingController(_BaseController):
    def start_all(self, **_kwargs):
        self._inner.start("alpha")
        return {"projects": {"alpha": {"action": "start"}}}

    def assess(self, key):
        return self._inner.assess(key)


class _NoStartController(_StartingController):
    def start_all(self, **_kwargs):
        raise AssertionError("被拒绝的控制器不应启动项目")


def _Proc(argv, kwargs):
    class P:
        pid = 4242
    return P()


class TestCliWiring(unittest.TestCase):
    def test_the_three_commands_parse(self):
        parser = fleet_cli.build_parser()
        for argv in (["--specs", "s.json", "serve"],
                     ["--specs", "s.json", "install-autostart", "--dry-run"],
                     ["--specs", "s.json", "remove-autostart"]):
            args = parser.parse_args(argv)
            self.assertIn(args.command, ("serve", "install-autostart",
                                        "remove-autostart"))

    def test_install_reaches_the_module_with_the_control_root(self):
        from unittest import mock

        seen = {}

        def spy(specs, control, **kwargs):
            seen.update(specs=specs, control=control, **kwargs)
            return 0

        with TemporaryDirectory(prefix="p5cli_") as tmp:
            specs = Path(tmp) / "specs.json"
            specs.write_text("{}", encoding="utf-8")
            with mock.patch.object(fleet_autostart, "install", spy):
                rc = fleet_cli.main(["--specs", str(specs), "--control-root",
                                     str(Path(tmp) / "c"), "install-autostart"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["control"], str(Path(tmp) / "c"))


if __name__ == "__main__":
    unittest.main()
