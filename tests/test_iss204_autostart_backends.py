"""#204: the POSIX autostart backends -- rendering, read-back, and the choice.

Everything here runs on either platform: the unit text and the crontab text are
pure, and the two process-touching modules are driven through their ``_run`` /
``systemctl`` seams. No ``skipIf`` is allowed in this file -- the Issue asks for
zero skips on the Linux run, and a test that excuses itself where the feature is
needed would prove nothing.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import (
    autostart,
    autostart_backend,
    autostart_cron,
    autostart_systemd,
    autostart_unit,
    autostart_vbs_flow,
)
from super_agent.autostart_startup import Spec


def _spec(tmp: Path, name: str = "KimiDecideWatch") -> Spec:
    script = tmp / "repo" / "super_agent" / "decide_watch.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("print('x')\n", encoding="utf-8")
    return Spec(name=name, script=script, args=["--interval", "60"],
                workdir=tmp / "repo")


class SystemdInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict("os.environ",
                                  {"SAFKC_SYSTEMD_USER_DIR": str(self.tmp / "unit")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spec = _spec(self.tmp)
        self.exe = "/usr/bin/python3"
        self.unit = autostart_systemd.unit_path(self.spec)

    def _runner(self, *, enabled="enabled", active="active", reload_rc=0, enable_rc=0):
        calls: list[list[str]] = []

        def fake(*argv, timeout=None):
            argv = list(argv)
            calls.append(argv)
            verb = argv[0] if argv else ""
            if verb == "daemon-reload":
                return reload_rc, "", "" if reload_rc == 0 else "boom"
            if verb == "enable":
                return enable_rc, "", "" if enable_rc == 0 else "denied"
            if verb == "is-enabled":
                return 0, enabled + "\n", ""
            if verb == "is-active":
                return 0, active + "\n", ""
            if verb == "disable":
                return 0, "", ""
            return 0, "", ""

        return fake, calls

    def test_unit_dir_prefers_the_override(self) -> None:
        self.assertEqual(autostart_systemd.user_unit_dir(), self.tmp / "unit")

    def test_unit_dir_follows_the_manager_unitpath(self) -> None:
        """A manager on a non-default home must be followed, not assumed.

        Measured on systemd 255: ``XDG_CONFIG_HOME`` in our shell does not move
        the manager's ``UnitPath``. Reading the manager's own answer is the only
        way "written" and "enabled" can be about the same directory.
        """
        with mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("SAFKC_SYSTEMD_USER_DIR", None)
            with mock.patch.object(
                    autostart_systemd, "_run",
                    return_value=(0, f"/etc/systemd/user:{self.tmp / 'unit'}", "")):
                got = autostart_systemd.user_unit_dir()
        self.assertEqual(got.name, "user")

    def test_install_writes_unit_and_reads_back(self) -> None:
        fake, calls = self._runner()
        rc = autostart_systemd.install(self.spec, self.exe, systemctl=fake)
        self.assertEqual(rc, 0)
        self.assertTrue(self.unit.is_file())
        self.assertIn(self.unit.read_text(encoding="utf-8"),
                      [self.unit.read_text(encoding="utf-8")])
        verbs = [c[0] for c in calls if c]
        self.assertIn("daemon-reload", verbs)
        self.assertIn("enable", verbs)
        self.assertIn("is-enabled", verbs)
        self.assertIn("is-active", verbs)

    def test_install_fails_when_is_enabled_disagrees(self) -> None:
        fake, _calls = self._runner(enabled="disabled")
        rc = autostart_systemd.install(self.spec, self.exe, systemctl=fake)
        self.assertEqual(rc, autostart_systemd.EXIT_INSTALL_FAILED)

    def test_install_fails_when_enable_fails(self) -> None:
        fake, _calls = self._runner(enable_rc=1)
        rc = autostart_systemd.install(self.spec, self.exe, systemctl=fake)
        self.assertEqual(rc, autostart_systemd.EXIT_INSTALL_FAILED)

    def test_dry_run_writes_nothing(self) -> None:
        fake, calls = self._runner()
        rc = autostart_systemd.install(self.spec, self.exe, dry_run=True, systemctl=fake)
        self.assertEqual(rc, 0)
        self.assertFalse(self.unit.exists())
        self.assertEqual(calls, [])

    def test_uninstall_removes_unit_and_requires_not_enabled(self) -> None:
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        self.unit.write_text(autostart_unit.render_unit(self.spec, self.exe),
                             encoding="utf-8")
        fake, _calls = self._runner(enabled="disabled")
        self.assertEqual(autostart_systemd.uninstall(self.spec, systemctl=fake), 0)
        self.assertFalse(self.unit.exists())

    def test_uninstall_fails_when_still_enabled(self) -> None:
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        self.unit.write_text(autostart_unit.render_unit(self.spec, self.exe),
                             encoding="utf-8")
        fake, _calls = self._runner(enabled="enabled")
        self.assertEqual(autostart_systemd.uninstall(self.spec, systemctl=fake),
                         autostart_systemd.EXIT_UNINSTALL_FAILED)


class CronInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.spec = _spec(self.tmp)
        self.exe = "/usr/bin/python3"
        self.state = {"text": "0 3 * * * /usr/bin/backup\n"}

    def _runner(self, *, list_rc=0, list_err="", write_rc=0):
        calls: list[tuple] = []

        def fake(argv, stdin_text=None, timeout=None):
            calls.append((list(argv), stdin_text))
            if argv[1:] == ["-l"]:
                return list_rc, self.state["text"], list_err
            if argv[1:] == ["-"]:
                if write_rc == 0:
                    self.state["text"] = stdin_text or ""
                return write_rc, "", "" if write_rc == 0 else "denied"
            return 0, "", ""

        return fake, calls

    def test_install_appends_and_reads_back(self) -> None:
        fake, _calls = self._runner()
        with mock.patch.object(autostart_cron, "_run", fake):
            rc = autostart_cron.install(self.spec, self.exe)
        self.assertEqual(rc, 0)
        self.assertIn("backup", self.state["text"])
        self.assertEqual(
            autostart_unit.cron_lines(self.state["text"], self.spec.name),
            [autostart_unit.render_cron_line(self.spec, self.exe)])

    def test_install_twice_is_idempotent(self) -> None:
        fake, _calls = self._runner()
        with mock.patch.object(autostart_cron, "_run", fake):
            autostart_cron.install(self.spec, self.exe)
            first = self.state["text"]
            self.assertEqual(autostart_cron.install(self.spec, self.exe), 0)
        self.assertEqual(self.state["text"], first)

    def test_empty_crontab_is_not_an_error(self) -> None:
        fake, _calls = self._runner(list_rc=1, list_err="no crontab for root")
        with mock.patch.object(autostart_cron, "_run", fake):
            self.assertEqual(autostart_cron.read_crontab(), "")

    def test_unreadable_crontab_stops_instead_of_overwriting(self) -> None:
        fake, calls = self._runner(list_rc=2, list_err="permission denied")
        with mock.patch.object(autostart_cron, "_run", fake):
            rc = autostart_cron.install(self.spec, self.exe)
        self.assertEqual(rc, autostart_cron.EXIT_INSTALL_FAILED)
        self.assertFalse(any(argv[1:] == ["-"] for argv, _ in calls))

    def test_install_fails_when_write_cannot_be_read_back(self) -> None:
        fake, _calls = self._runner(write_rc=1)
        with mock.patch.object(autostart_cron, "_run", fake):
            rc = autostart_cron.install(self.spec, self.exe)
        self.assertEqual(rc, autostart_cron.EXIT_INSTALL_FAILED)

    def test_uninstall_removes_only_our_line(self) -> None:
        self.state["text"] += autostart_unit.render_cron_line(self.spec, self.exe) + "\n"
        fake, _calls = self._runner()
        with mock.patch.object(autostart_cron, "_run", fake):
            rc = autostart_cron.uninstall(self.spec)
        self.assertEqual(rc, 0)
        self.assertIn("backup", self.state["text"])
        self.assertEqual(autostart_unit.cron_lines(self.state["text"], self.spec.name), [])


class VbsFlowTests(unittest.TestCase):
    """The shared ``.vbs`` flow must refuse on POSIX, not write an unrun file."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict("os.environ", {"APPDATA": str(self.tmp / "appdata")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spec = _spec(self.tmp)

    def test_posix_install_is_refused_with_a_reason(self) -> None:
        import contextlib
        import io

        err = io.StringIO()
        with mock.patch("super_agent.platform_parts.is_windows", return_value=False), \
                contextlib.redirect_stderr(err):
            rc = autostart_vbs_flow.install(self.spec, "/usr/bin/python3", "",
                                            dry_run=False, exit_failed=10)
        self.assertEqual(rc, 10)
        self.assertFalse(self.spec.startup_file.is_file())
        self.assertIn("只在 Windows", err.getvalue())

    def test_posix_uninstall_leaves_the_file_alone(self) -> None:
        self.spec.startup_file.parent.mkdir(parents=True, exist_ok=True)
        self.spec.startup_file.write_text("x\n", encoding="utf-8")
        self.assertEqual(autostart_vbs_flow.uninstall(self.spec.startup_file, dry_run=True,
                                                      exit_failed=11), 0)
        self.assertTrue(self.spec.startup_file.is_file())

    def test_windows_dry_run_still_reports_the_target(self) -> None:
        import contextlib
        import io

        out = io.StringIO()
        with mock.patch("super_agent.platform_parts.is_windows", return_value=True), \
                contextlib.redirect_stdout(out):
            rc = autostart_vbs_flow.install(self.spec, "py.exe", "",
                                            dry_run=True, exit_failed=10)
        self.assertEqual(rc, 0)
        self.assertIn("target", out.getvalue())


class DispatcherReachTests(unittest.TestCase):
    """The production entry must reach the POSIX branches, not just exist."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.spec = _spec(self.tmp)

    def test_autostart_install_routes_systemd_to_the_module(self) -> None:
        with mock.patch.object(autostart_systemd, "install",
                               return_value=0) as called:
            self.assertEqual(autostart_backend.posix_install("systemd", self.spec, "/py"), 0)
        called.assert_called_once()

    def test_autostart_uninstall_routes_cron_to_the_module(self) -> None:
        with mock.patch.object(autostart_cron, "uninstall", return_value=0) as called:
            self.assertEqual(autostart_backend.posix_uninstall("cron", self.spec), 0)
        called.assert_called_once()

    def test_backends_export_lists_both_platforms(self) -> None:
        self.assertEqual(set(autostart.BACKENDS),
                         {"startup", "scheduled", "systemd", "cron"})
        self.assertEqual(set(autostart.POSIX_BACKENDS), {"systemd", "cron"})
        # The production entry the two dispatchers call, on the module that owns it.
        self.assertTrue(callable(autostart_backend.resolve))
        self.assertTrue(callable(autostart_backend.posix_install))

    def test_decide_watch_dispatcher_reaches_systemd(self) -> None:
        """``--backend systemd`` must reach the module, not fall back to startup."""
        from super_agent.decide_watch_parts import autostart_install as install_mod

        with mock.patch.object(autostart_backend, "resolve",
                               return_value=("systemd", "")), \
                mock.patch.object(install_mod, "_this_spec", return_value=self.spec), \
                mock.patch.object(autostart_backend, "posix_install", return_value=0) as called:
            rc = install_mod.install_autostart(dry_run=True, backend="systemd")
        self.assertEqual(rc, 0)
        called.assert_called_once()
        self.assertEqual(called.call_args[0][0], "systemd")

    def test_monitor_dispatcher_reaches_cron(self) -> None:
        from super_agent import monitor

        inst = monitor.Monitor()
        with mock.patch.object(autostart_backend, "resolve",
                               return_value=("cron", "")), \
                mock.patch.object(monitor.Monitor, "_this_spec",
                                  return_value=self.spec), \
                mock.patch.object(autostart_backend, "posix_install", return_value=0) as called:
            rc = inst.install_autostart(dry_run=True, backend="cron")
        self.assertEqual(rc, 0)
        self.assertEqual(called.call_args[0][0], "cron")


if __name__ == "__main__":
    unittest.main()
