"""#204: pure rendering and backend choice -- no process, no filesystem seam.

Split out of ``test_iss204_autostart_backends.py``: that file grew past the 300
logic-line target once the install/uninstall branches were covered, and these
tests answer a different question ("is the text right / which backend is
picked") from the ones that drive a fake ``systemctl`` and a fake ``crontab``.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from super_agent import autostart_backend, autostart_cron, autostart_unit
from super_agent.autostart_backend import Host
from super_agent.autostart_startup import Spec


def make_spec(tmp: Path, name: str = "KimiDecideWatch") -> Spec:
    script = tmp / "repo" / "super_agent" / "decide_watch.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("print('x')\n", encoding="utf-8")
    return Spec(name=name, script=script, args=["--interval", "60"],
                workdir=tmp / "repo")


class UnitRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.spec = make_spec(self.tmp)
        self.exe = "/usr/bin/python3"

    def test_unit_has_the_three_sections(self) -> None:
        text = autostart_unit.render_unit(self.spec, self.exe)
        for head in ("[Unit]", "[Service]", "[Install]"):
            self.assertIn(head, text)

    def test_unit_names_the_script_the_args_and_the_workdir(self) -> None:
        text = autostart_unit.render_unit(self.spec, self.exe)
        self.assertIn(str(self.spec.script), text)
        self.assertIn("--interval", text)
        self.assertIn("--interval 60", text)
        self.assertIn(f"WorkingDirectory={self.spec.workdir}", text)
        self.assertIn("WantedBy=default.target", text)

    def test_render_is_deterministic(self) -> None:
        self.assertEqual(autostart_unit.render_unit(self.spec, self.exe),
                         autostart_unit.render_unit(self.spec, self.exe))

    def test_path_with_a_space_is_quoted(self) -> None:
        spec = Spec(name="X", script=self.tmp / "a b" / "m.py",
                    workdir=self.tmp / "a b")
        start = autostart_unit.exec_start(spec, "/usr/bin/python3")
        self.assertIn("'", start)

    def test_verify_text_rejects_a_changed_workdir(self) -> None:
        text = autostart_unit.render_unit(self.spec, self.exe)
        fails = autostart_unit.verify_unit_text(
            self.spec, self.exe, text.replace(str(self.spec.workdir), "/elsewhere"))
        self.assertTrue(fails)

    def test_verify_text_accepts_the_rendered_unit(self) -> None:
        text = autostart_unit.render_unit(self.spec, self.exe)
        self.assertEqual(autostart_unit.verify_unit_text(self.spec, self.exe, text), [])


class CronRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.spec = make_spec(self.tmp)

    def test_line_is_at_reboot_with_marker(self) -> None:
        line = autostart_unit.render_cron_line(self.spec, "/usr/bin/python3")
        self.assertTrue(line.startswith("@reboot cd "))
        self.assertTrue(line.endswith(f"{autostart_unit.CRON_MARKER}{self.spec.name}"))
        self.assertIn(str(self.spec.script), line)

    def test_upsert_replaces_only_our_line(self) -> None:
        mine = autostart_unit.render_cron_line(self.spec, "/usr/bin/python3")
        old = (f"@reboot cd /old && /usr/bin/python3 /old/x.py  "
               f"{autostart_unit.CRON_MARKER}{self.spec.name}\n")
        other = "0 3 * * * /usr/bin/backup\n"
        new_text, removed = autostart_unit.upsert_cron_entry(
            other + old, self.spec.name, mine)
        self.assertEqual(removed, 1)
        self.assertIn(other.strip(), new_text)
        self.assertNotIn("/old/x.py", new_text)
        self.assertEqual(autostart_unit.cron_lines(new_text, self.spec.name), [mine])

    def test_strip_leaves_other_users_lines(self) -> None:
        mine = autostart_unit.render_cron_line(self.spec, "/usr/bin/python3")
        text = "0 3 * * * /usr/bin/backup\n" + mine + "\n"
        new_text, removed = autostart_unit.strip_cron_entry(text, self.spec.name)
        self.assertEqual(removed, 1)
        self.assertIn("backup", new_text)
        self.assertEqual(autostart_unit.cron_lines(new_text, self.spec.name), [])

    def test_two_parts_do_not_cross_remove(self) -> None:
        bus = make_spec(self.tmp, "KimiWssBus")
        line_bus = autostart_unit.render_cron_line(bus, "/usr/bin/python3")
        line_dw = autostart_unit.render_cron_line(self.spec, "/usr/bin/python3")
        text = line_bus + "\n" + line_dw + "\n"
        new_text, removed = autostart_unit.strip_cron_entry(text, self.spec.name)
        self.assertEqual(removed, 1)
        self.assertEqual(autostart_unit.cron_lines(new_text, "KimiWssBus"), [line_bus])


class BackendChoiceTests(unittest.TestCase):
    def test_windows_defaults_to_startup(self) -> None:
        self.assertEqual(autostart_backend.default_backend(
            Host(on_windows=True, has_systemd=True)), "startup")

    def test_posix_prefers_systemd(self) -> None:
        self.assertEqual(autostart_backend.default_backend(
            Host(on_windows=False, has_systemd=True)), "systemd")

    def test_posix_without_systemd_falls_to_cron(self) -> None:
        self.assertEqual(autostart_backend.default_backend(
            Host(on_windows=False, has_systemd=False)), "cron")

    def test_empty_request_takes_the_platform_default(self) -> None:
        self.assertEqual(autostart_backend.resolve(
            "", host=Host(False, True)), ("systemd", ""))

    def test_windows_only_name_is_refused_on_posix(self) -> None:
        backend, problem = autostart_backend.resolve(
            "scheduled", host=Host(False, True))
        self.assertEqual(backend, "")
        self.assertIn("只在 Windows", problem)

    def test_posix_name_is_refused_on_windows(self) -> None:
        backend, problem = autostart_backend.resolve(
            "systemd", host=Host(True, False))
        self.assertEqual(backend, "")
        self.assertIn("只在 POSIX", problem)

    def test_unknown_name_is_refused_not_defaulted(self) -> None:
        backend, problem = autostart_backend.resolve("nope", host=Host(True, True))
        self.assertEqual(backend, "")
        self.assertIn("未知后端", problem)


class CronShapeTests(unittest.TestCase):
    """The line shape is what the read-back compares, so pin it directly."""

    def test_two_parts_render_different_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bus = make_spec(Path(tmp), "KimiWssBus")
            watch = make_spec(Path(tmp), "KimiDecideWatch")
            self.assertNotEqual(
                autostart_unit.render_cron_line(bus, "/py"),
                autostart_unit.render_cron_line(watch, "/py"))

    def test_cron_lines_ignores_a_bare_marker_without_name(self) -> None:
        text = f"@reboot echo hi  {autostart_unit.CRON_MARKER}\n"
        self.assertEqual(autostart_unit.cron_lines(text, "KimiWssBus"), [])
        self.assertIsNotNone(autostart_cron.read_crontab)


class ModuleEntryTests(unittest.TestCase):
    """#204 r4: ``-m <module>`` entries must render on every backend.

    Why this exists: ``super_agent.launcher`` cannot run by file path
    (``ImportError: attempted relative import``), so the cron/unit renderers need
    a module form. Rendering it correctly in one backend and wrongly in another
    is the defect this pins.
    """

    def setUp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.spec = make_spec(Path(tmp), "KimiWssBus")
        self.spec.module = "super_agent.launcher"
        self.spec.args = ["--mode=assist"]

    def test_entry_words_prefers_the_module(self) -> None:
        self.assertEqual(self.spec.entry_words(), ["-m", "super_agent.launcher"])

    def test_without_module_the_script_path_is_used(self) -> None:
        # 用临时目录而不是 Path(".")：make_spec 会在其下建 repo/super_agent/，
        # 相对 cwd 建就等于往仓根写垃圾（实测生成了 repo/super_agent/）。
        stray = Path.cwd() / "repo"
        existed = stray.exists()
        with tempfile.TemporaryDirectory() as tmp:
            spec = make_spec(Path(tmp), "X")
            self.assertEqual(spec.entry_words(), [str(spec.script)])
        if not existed:
            self.assertFalse(stray.exists(), "测试不应在仓根留下 repo/")

    def test_exec_start_carries_dash_m(self) -> None:
        start = autostart_unit.exec_start(self.spec, "/usr/bin/python3")
        self.assertIn("-m super_agent.launcher", start)
        self.assertNotIn("launcher.py", start)

    def test_cron_line_carries_dash_m(self) -> None:
        line = autostart_unit.render_cron_line(self.spec, "/usr/bin/python3")
        self.assertIn("-m super_agent.launcher", line)
        self.assertNotIn("launcher.py", line)

    def test_unit_and_cron_agree_on_the_entry(self) -> None:
        exe = "/usr/bin/python3"
        self.assertIn("-m super_agent.launcher",
                      autostart_unit.render_unit(self.spec, exe))
        self.assertIn("-m super_agent.launcher",
                      autostart_unit.render_cron_line(self.spec, exe))


if __name__ == "__main__":
    unittest.main()
