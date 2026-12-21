"""Regression: injected installs never reach the operator's real autostart files.

The 2026-12-09 leak incident: ``fleet_autostart.install`` passed ``unit_dir`` to
its **scanner** but not to the POSIX writer, so a test that injected a fake tree
scanned the fake tree and wrote ``~/.config/systemd/user/FleetController.service``
- then ran the real ``systemctl``. These cases pin the fix from the outside:

1. an injected ``unit_dir`` lands the unit inside it, and the real user unit
   directory (when readable) is byte-for-byte unchanged;
2. an injection the writer would escape is refused before writing;
3. ``systemctl`` is an injectable seam, so a test never runs the real one;
4. the same holds for the cron pair and the Windows startup folder.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import autostart_startup, autostart_systemd, fleet_autostart
from super_agent.autostart_backend import Host

WIN = Host(on_windows=True, has_systemd=False)
POSIX_SYSTEMD = Host(on_windows=False, has_systemd=True)
POSIX_CRON = Host(on_windows=False, has_systemd=False)


def _healthy(*args: str):
    """A ``systemctl --user`` stand-in that reports the unit as enabled+active."""
    if args[0] == "is-enabled":
        return 0, "enabled", ""
    if args[0] == "is-active":
        return 0, "active", ""
    return 0, "", ""


def _snapshot(directory: Path) -> dict:
    """``{relative path: bytes}`` for a directory tree; missing dir is empty."""
    if not directory.is_dir():
        return {}
    return {str(path.relative_to(directory)): path.read_bytes()
            for path in directory.rglob("*") if path.is_file()}


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="p5leak_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.specs = self.root / "specs.json"
        self.specs.write_text(json.dumps({}), encoding="utf-8")
        self.control = self.root / "control"
        self.units = self.root / "units"
        self.units.mkdir()
        self.startup = self.root / "Startup"
        self.startup.mkdir()
        saved = autostart_startup.startup_dir
        self.addCleanup(setattr, autostart_startup, "startup_dir", saved)
        autostart_startup.startup_dir = lambda: self.startup


class TestSystemdInjectionReachesTheWriter(_Base):
    def test_the_unit_lands_in_the_injected_directory(self):
        calls: list[str] = []

        def fake_systemctl(*args: str):
            calls.append(args[0])
            # ``verify`` asks these two; answer them like a healthy enable.
            if args[0] in ("is-enabled", "is-active"):
                return 0, "enabled" if args[0] == "is-enabled" else "active", ""
            return 0, "", ""

        rc = fleet_autostart.install(
            self.specs, self.control, host=POSIX_SYSTEMD, unit_dir=self.units,
            startup_dir=self.startup, systemctl=fake_systemctl,
            crontab=lambda: "", windowless=lambda: ("python3", ""))
        self.assertEqual(rc, 0)
        self.assertTrue((self.units / "FleetController.service").is_file())
        self.assertEqual(calls[0], "daemon-reload")
        self.assertNotIn("enable", calls[:1])

    def test_the_real_user_unit_directory_is_not_written(self):
        """The criterion the incident cleanup checked by hand, now a test."""
        real = autostart_systemd.user_unit_dir()
        before = _snapshot(real)
        rc = fleet_autostart.install(
            self.specs, self.control, host=POSIX_SYSTEMD, unit_dir=self.units,
            startup_dir=self.startup, systemctl=_healthy, crontab=lambda: "",
            windowless=lambda: ("python3", ""))
        self.assertEqual(rc, 0)
        self.assertEqual(_snapshot(real), before,
                         "注入 unit_dir 时写到了真实用户单元目录")

    def test_an_injected_systemctl_is_the_only_one_run(self):
        seen: list[tuple] = []

        def fake(*args: str):
            seen.append(args)
            if args[0] in ("is-enabled", "is-active"):
                return 0, "enabled" if args[0] == "is-enabled" else "active", ""
            return 0, "", ""

        with mock.patch.object(autostart_systemd, "_systemctl",
                               side_effect=AssertionError("真实 systemctl 被调用")):
            rc = fleet_autostart.install(
                self.specs, self.control, host=POSIX_SYSTEMD,
                unit_dir=self.units, startup_dir=self.startup,
                systemctl=fake, crontab=lambda: "",
                windowless=lambda: ("python3", ""))
        self.assertEqual(rc, 0)
        self.assertTrue(seen, "注入的 systemctl 没有被使用")

    def test_the_unit_is_idempotent_in_the_injected_directory(self):
        kwargs = {"host": POSIX_SYSTEMD, "unit_dir": self.units,
                  "startup_dir": self.startup, "systemctl": _healthy,
                  "crontab": lambda: "", "windowless": lambda: ("python3", "")}
        self.assertEqual(fleet_autostart.install(self.specs, self.control, **kwargs), 0)
        first = (self.units / "FleetController.service").read_bytes()
        self.assertEqual(fleet_autostart.install(self.specs, self.control, **kwargs), 0)
        self.assertEqual((self.units / "FleetController.service").read_bytes(), first)


class TestEscapingWriteIsRefused(_Base):
    def test_a_writer_outside_the_injection_is_refused(self):
        """Simulate the old defect: the writer resolves the real directory."""
        real = self.root / "real-units"
        with mock.patch.object(autostart_systemd, "unit_path",
                               lambda spec, unit_dir=None: real / "FleetController.service"):
            rc = fleet_autostart.install(
                self.specs, self.control, host=POSIX_SYSTEMD,
                unit_dir=self.units, startup_dir=self.startup,
                systemctl=lambda *a: (0, "", ""), crontab=lambda: "",
                windowless=lambda: ("python3", ""))
        self.assertEqual(rc, fleet_autostart.EXIT_INPUT)
        self.assertFalse((real / "FleetController.service").exists())

    def test_the_refusal_says_which_path_escaped(self):
        import contextlib
        import io

        real = self.root / "real-units"
        err = io.StringIO()
        with (mock.patch.object(
                  autostart_systemd, "unit_path",
                  lambda spec, unit_dir=None: real / "FleetController.service"),
              contextlib.redirect_stderr(err)):
                fleet_autostart.install(
                    self.specs, self.control, host=POSIX_SYSTEMD,
                    unit_dir=self.units, startup_dir=self.startup,
                    systemctl=lambda *a: (0, "", ""), crontab=lambda: "",
                    windowless=lambda: ("python3", ""))
        self.assertIn(str(self.units), err.getvalue())
        self.assertIn("FleetController.service", err.getvalue())

    def test_no_injection_keeps_the_production_path(self):
        """The production call injects nothing; the guard must not fire."""
        self.assertEqual(
            fleet_autostart._write_path_problem(
                backend="systemd",
                spec=fleet_autostart.spec_for(self.specs, self.control)),
            "")


class TestCronInjectionReachesTheWriter(_Base):
    def test_an_injected_pair_drives_read_and_write(self):
        store = {"text": ""}

        def read():
            return store["text"]

        def write(text):
            store["text"] = text

        with mock.patch("super_agent.autostart_cron.write_crontab",
                        side_effect=AssertionError("真实 crontab 被写入")):
            rc = fleet_autostart.install(
                self.specs, self.control, host=POSIX_CRON,
                unit_dir=self.units, startup_dir=self.startup,
                crontab=(read, write), windowless=lambda: ("python3", ""))
        self.assertEqual(rc, 0)
        self.assertIn("FleetController", store["text"])

    def test_a_lone_reader_is_refused_before_any_write(self):
        with mock.patch("super_agent.autostart_cron.write_crontab",
                        side_effect=AssertionError("真实 crontab 被写入")):
            rc = fleet_autostart.install(
                self.specs, self.control, host=POSIX_CRON,
                unit_dir=self.units, startup_dir=self.startup,
                crontab=lambda: "", windowless=lambda: ("python3", ""))
        self.assertEqual(rc, fleet_autostart.EXIT_INPUT)

    def test_remove_uses_the_injected_pair(self):
        store = {"text": ""}

        def read():
            return store["text"]

        def write(text):
            store["text"] = text

        fleet_autostart.install(self.specs, self.control, host=POSIX_CRON,
                                unit_dir=self.units, startup_dir=self.startup,
                                crontab=(read, write),
                                windowless=lambda: ("python3", ""))
        self.assertEqual(
            fleet_autostart.remove(host=POSIX_CRON, startup_dir=self.startup,
                                   unit_dir=self.units,
                                   crontab=(read, write)), 0)
        self.assertNotIn("FleetController", store["text"])


class TestStartupInjectionReachesTheWriter(_Base):
    # The .vbs/startup-folder backend refuses on POSIX (rc=10 is its correct
    # answer there); these cases exercise that writer, so they run on Windows.
    @unittest.skipUnless(sys.platform == "win32", ".vbs 后端只在 Windows 可装")
    def test_the_vbs_lands_in_the_injected_startup_folder(self):
        rc = fleet_autostart.install(
            self.specs, self.control, host=WIN, unit_dir=self.units,
            startup_dir=self.startup, windowless=lambda: ("pythonw.exe", ""))
        self.assertEqual(rc, 0)
        self.assertTrue((self.startup / "FleetController.vbs").is_file())

    def test_a_startup_dir_escape_is_refused(self):
        from super_agent.autostart_startup import Spec

        elsewhere = self.root / "elsewhere" / "FleetController.vbs"
        with mock.patch.object(Spec, "startup_file",
                               new_callable=mock.PropertyMock,
                               return_value=elsewhere):
            rc = fleet_autostart.install(
                self.specs, self.control, host=WIN, unit_dir=self.units,
                startup_dir=self.startup, windowless=lambda: ("pythonw.exe", ""))
        self.assertEqual(rc, fleet_autostart.EXIT_INPUT)
        self.assertFalse(elsewhere.exists())


if __name__ == "__main__":
    unittest.main()
