"""#204 r5: the POSIX entry must name something that can actually start.

The r4 delivery rendered ``-m <module>`` correctly and had no production caller,
so the unit still named ``decide_watch.py`` -- a library that refuses to run by
path (``ImportError``) and refuses ``-m`` too (ten injections, no flags). The
tests here pin the production decision rather than the rendering helper:

* the launcher is the only self-sufficient entry, and the flags it needs are
  global, i.e. **before** ``run``;
* both production ``_this_spec`` callers produce it;
* a flag whose value is unknown is omitted, never defaulted;
* the read-back accepts what the renderer wrote for a module-shaped spec.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import autostart_entry, autostart_unit
from super_agent.autostart_startup import Spec, render_vbs, verify_vbs

LAUNCHER = "super_agent.launcher"


def _spec(tmp: Path, name: str = "KimiDecideWatch") -> Spec:
    script = tmp / "repo" / "super_agent" / "decide_watch.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("print('x')\n", encoding="utf-8")
    return Spec(name=name, script=script, workdir=tmp / "repo")


class LauncherArgsTests(unittest.TestCase):
    def test_run_is_last(self) -> None:
        """argparse hangs the global flags on the top-level parser (r3 P0)."""
        args = autostart_entry.launcher_args(
            mode="assist", source="live", state_dir="/s", config="/c",
            allowlist="/a")
        self.assertEqual(args[-1], "run")
        for flag in ("--mode", "--source", "--state-dir", "--config", "--allowlist"):
            self.assertLess(args.index(flag), args.index("run"))

    def test_empty_values_are_omitted_not_defaulted(self) -> None:
        args = autostart_entry.launcher_args(state_dir="/s")
        self.assertEqual(args, ["--state-dir", "/s", "run"])

    def test_whitespace_only_is_omitted(self) -> None:
        self.assertEqual(autostart_entry.launcher_args(mode="   "), ["run"])

    def test_every_flag_matches_the_launcher_parser(self) -> None:
        """A flag the parser does not declare is ``unrecognized arguments``."""
        from super_agent import launcher_cli

        parser = launcher_cli.build_parser()
        args = autostart_entry.launcher_args(
            mode="assist", source="live", state_dir="/s", config="/c",
            allowlist="/a")
        parsed = parser.parse_args(list(args))
        self.assertEqual(parsed.command, "run")
        self.assertEqual(parsed.mode, "assist")
        self.assertEqual(parsed.allowlist, "/a")


class SpecForTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.spec = _spec(self.tmp)

    def test_module_is_the_launcher(self) -> None:
        spec = autostart_entry.spec_for(self.spec, state="/s", config_path="/c")
        self.assertEqual(spec.module, LAUNCHER)
        self.assertEqual(spec.entry_words(), ["-m", LAUNCHER])

    def test_renderers_name_the_module_not_the_script(self) -> None:
        spec = autostart_entry.spec_for(self.spec, state="/s", config_path="/c")
        unit = autostart_unit.render_unit(spec, "/usr/bin/python3")
        cron = autostart_unit.render_cron_line(spec, "/usr/bin/python3")
        for text in (unit, cron):
            self.assertIn(f"-m {LAUNCHER}", text)
            self.assertNotIn("decide_watch.py", text)
        self.assertIn("run", unit)

    def test_absent_config_value_is_not_passed(self) -> None:
        spec = autostart_entry.spec_for(self.spec, state="/s", config_path=None)
        self.assertNotIn("--config", spec.args)

    def test_mode_and_source_come_from_the_engine_config(self) -> None:
        spec = autostart_entry.spec_for(
            self.spec, state="/s", config_path=None,
            config={"mode": "assist", "github": {"source": "live"}})
        self.assertIn("assist", spec.args)
        self.assertIn("live", spec.args)

    def test_declared_allowlist_path_is_used(self) -> None:
        cfg = self.tmp / "engine.json"
        cfg.write_text(json.dumps(
            {"engine": {"project_allowlist": "/declared/allowlist.json"}}),
            encoding="utf-8")
        spec = autostart_entry.spec_for(self.spec, state="/s", config_path=cfg)
        self.assertIn("/declared/allowlist.json", spec.args)

    def test_undeclared_mode_and_source_are_reported(self) -> None:
        """Silent defaults are observe/none: a login engine that acts on nothing."""
        spec = autostart_entry.spec_for(self.spec, state="/s", config_path=None)
        self.assertIn("只读", spec.entry_note)
        self.assertIn("不连 GitHub", spec.entry_note)

    def test_declared_mode_and_source_produce_no_note(self) -> None:
        spec = autostart_entry.spec_for(
            self.spec, state="/s", config_path=None,
            config={"mode": "assist", "github": {"source": "live"}})
        self.assertEqual(spec.entry_note, "")


class SiblingAllowlistTests(unittest.TestCase):
    """#204 r6: a ``null`` engine.project_allowlist still finds the sibling table.

    QA measured the gap: the flag was omitted, the launcher fell back to
    ``<checkout>/config/allowlist.json`` (zero projects), and the engine reported
    ``degraded=false`` while dispatching nothing (``fail_loud.md`` §2.3).
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.wb = self.tmp / "new_workbench"
        (self.wb / "config").mkdir(parents=True)
        (self.wb / "data").mkdir()
        (self.wb / "allowlist.json").write_text('{"projects": {}}', encoding="utf-8")

    def _config(self, value) -> Path:
        cfg = self.wb / "config" / "agent.json"
        cfg.write_text(json.dumps({"engine": {"project_allowlist": value}}),
                       encoding="utf-8")
        return cfg

    def test_null_declaration_falls_back_to_the_sibling_table(self) -> None:
        cfg = self._config(None)
        self.assertEqual(autostart_entry.allowlist_for(cfg, self.wb / "data"),
                         str(self.wb / "allowlist.json"))

    def test_missing_key_falls_back_too(self) -> None:
        cfg = self.wb / "config" / "agent.json"
        cfg.write_text(json.dumps({"engine": {}}), encoding="utf-8")
        self.assertEqual(autostart_entry.allowlist_for(cfg, self.wb / "data"),
                         str(self.wb / "allowlist.json"))

    def test_state_root_alone_is_enough(self) -> None:
        """``monitor`` injects no config path; its state root still names the root."""
        self.assertEqual(autostart_entry.allowlist_for(None, self.wb / "data"),
                         str(self.wb / "allowlist.json"))

    def test_declared_value_wins_over_the_sibling(self) -> None:
        cfg = self._config("/declared/allowlist.json")
        self.assertEqual(autostart_entry.allowlist_for(cfg, self.wb / "data"),
                         "/declared/allowlist.json")

    def test_no_sibling_anywhere_still_omits_the_flag(self) -> None:
        """No path is invented: an empty answer stays empty."""
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        lonely = Path(other.name) / "lonely"
        lonely.mkdir()
        self.assertEqual(autostart_entry.allowlist_for(None, None), "")
        self.assertEqual(autostart_entry.allowlist_for(None, lonely), "")

    def test_a_bare_directory_without_workbench_files_is_refused(self) -> None:
        """The table alone is not evidence of a deployment."""
        stray = self.tmp / "stray"
        stray.mkdir()
        (stray / "allowlist.json").write_text("{}", encoding="utf-8")
        self.assertEqual(autostart_entry.sibling_allowlist(stray), "")

    def test_unparsable_config_still_raises(self) -> None:
        """A corrupt config is not "declares nothing" (fail_loud.md §2.3)."""
        bad = self.wb / "config" / "broken.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(autostart_entry.EntryConfigError):
            autostart_entry.allowlist_for(bad, self.wb / "data")

    def test_render_carries_the_sibling_path(self) -> None:
        cfg = self._config(None)
        tmp = self.tmp / "repo"
        script = tmp / "super_agent" / "decide_watch.py"
        script.parent.mkdir(parents=True)
        script.write_text("print('x')\n", encoding="utf-8")
        spec = autostart_entry.spec_for(
            Spec(name="KimiDecideWatch", script=script, workdir=tmp),
            state=self.wb / "data", config_path=cfg)
        unit = autostart_unit.render_unit(spec, "/usr/bin/python3")
        self.assertIn("--allowlist", unit)
        self.assertIn(str(self.wb / "allowlist.json"), unit)


class AllowlistDeclaredTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_missing_file_declares_nothing(self) -> None:
        self.assertEqual(autostart_entry.allowlist_declared(self.tmp / "nope.json"), "")

    def test_empty_arg_is_nothing(self) -> None:
        self.assertEqual(autostart_entry.allowlist_declared(None), "")

    def test_unparsable_file_raises_instead_of_reading_as_empty(self) -> None:
        """'no allowlist' and 'cannot read the allowlist' must stay distinct."""
        bad = self.tmp / "engine.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(autostart_entry.EntryConfigError):
            autostart_entry.allowlist_declared(bad)

    def test_unreadable_file_raises(self) -> None:
        broken = self.tmp / "dir_as_file.json"
        broken.mkdir()
        with self.assertRaises(autostart_entry.EntryConfigError):
            autostart_entry.allowlist_declared(broken)


class ProductionSpecTests(unittest.TestCase):
    """Both production constructors must produce a launcher entry."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_decide_watch_spec_points_at_the_launcher(self) -> None:
        from super_agent.decide_watch_parts import autostart_install as mod

        cfg = mock.Mock(autostart_name="DecisionWatch",
                        state_root=self.tmp / "state",
                        config_path=self.tmp / "engine.json",
                        workspace_root=self.tmp / "ws")
        mod.bind(config=lambda: cfg, windowless=lambda: ("/py", ""),
                 ps_json=lambda *_a, **_k: (0, {}, ""),
                 module_path=self.tmp / "super_agent" / "decide_watch.py")
        spec = mod._this_spec()
        self.assertEqual(spec.module, LAUNCHER)
        self.assertEqual(spec.entry_words(), ["-m", LAUNCHER])
        self.assertIn("--state-dir", spec.args)
        self.assertEqual(spec.args[-1], "run")

    def test_monitor_spec_points_at_the_launcher_without_a_config(self) -> None:
        from super_agent import monitor

        inst = monitor.Monitor(monitor.MonitorConfig(
            state_root=self.tmp / "state", workspace_root=self.tmp / "ws"))
        spec = inst._this_spec()
        self.assertEqual(spec.module, LAUNCHER)
        self.assertEqual(spec.args[-1], "run")
        # This module reads no engine config file; a path invented here is a guess.
        self.assertNotIn("--config", spec.args)


class VbsReadBackTests(unittest.TestCase):
    """QA P2: the read-back must accept what the renderer wrote for a module."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict("os.environ", {"APPDATA": str(self.tmp / "appdata")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spec = _spec(self.tmp)

    def test_module_entry_reads_back_clean(self) -> None:
        self.spec.module = LAUNCHER
        self.spec.args = ["run"]
        from super_agent.autostart_startup import write_vbs

        write_vbs(self.spec.startup_file, render_vbs(self.spec, "pythonw.exe"))
        self.assertEqual(verify_vbs(self.spec, "pythonw.exe"), [])

    def test_module_entry_still_catches_a_wrong_module(self) -> None:
        from super_agent.autostart_startup import write_vbs

        other = Spec(name=self.spec.name, script=self.spec.script,
                     workdir=self.spec.workdir, module="super_agent.decide_watch")
        write_vbs(other.startup_file, render_vbs(other, "pythonw.exe"))
        fails = verify_vbs(self.spec, "pythonw.exe")
        self.assertTrue(any("入口不符" in f for f in fails))

    def test_script_entry_reads_back_clean(self) -> None:
        from super_agent.autostart_startup import write_vbs

        write_vbs(self.spec.startup_file, render_vbs(self.spec, "pythonw.exe"))
        self.assertEqual(verify_vbs(self.spec, "pythonw.exe"), [])


#: Only the cases that *install through the scheduled backend* are skipped
#: (#209 r4 P0-1). The two template-integrity cases read the rendered strings
#: and pass everywhere; the three that drive ``flow.install`` hit the POSIX
#: refusal ('scheduled 只在 Windows 可用') and have nothing to assert there.
_SCHEDULED_BACKEND_ONLY = unittest.skipUnless(
    os.name == "nt",
    "Windows-only subject: drives the 'scheduled' backend, which renders "
    "PowerShell and registers a Scheduled Task; on POSIX autostart refuses it "
    "by design ('scheduled 只在 Windows 可用')")
class PowerShellTemplateTests(unittest.TestCase):
    """The templates are plain strings with their own tokens (#204 r5).

    Doubling braces to satisfy ``.format`` made the PowerShell unreadable and
    would silently mangle any brace a user path happened to contain. The values
    now arrive by ``replace`` on a token, so a token that never appears would
    drop the value silently -- which is exactly the "looks installed, starts
    nothing" shape this ticket is about.
    """

    def setUp(self) -> None:
        from super_agent import monitor_autostart

        self.calls: list[str] = []
        self.mod = monitor_autostart
        self.flow = monitor_autostart.Autostart(
            name="KimiMonitor", workdir="W", ps_json=self._record)

    def _record(self, script: str, timeout: float = 60.0):
        self.calls.append(script)
        return 0, {"ok": True}, ""

    def test_braces_are_balanced_in_both_templates(self) -> None:
        for text in (self.mod._REGISTER_PS, self.mod._UNREGISTER_PS):
            self.assertEqual(text.count("{"), text.count("}"), text)

    def test_every_register_token_is_present(self) -> None:
        for token in ("EXE", "ARGS", "WORKDIR", "NAME"):
            self.assertIn(token, self.mod._REGISTER_PS)

    @_SCHEDULED_BACKEND_ONLY
    def test_register_sends_every_value(self) -> None:
        spec = {"name": "T1", "execute": "E.exe", "arguments": "-a b",
                "workdir": "W", "execute_note": ""}
        self.flow.task_spec = lambda: spec
        self.flow.query_task = lambda: (self.calls.append("query") or spec)
        self.flow.install(dry_run=False, backend="scheduled")
        ps = self.calls[0]
        for value in ("E.exe", "-a b", "W", "T1"):
            self.assertIn(value, ps)

    @_SCHEDULED_BACKEND_ONLY
    def test_uninstall_sends_the_name(self) -> None:
        self.flow.query_task = lambda: None
        self.flow.uninstall(backend="scheduled", dry_run=False)
        self.assertIn("'KimiMonitor'", self.calls[0])

    @_SCHEDULED_BACKEND_ONLY
    def test_a_name_with_a_brace_survives(self) -> None:
        """``replace`` cannot be confused by a brace; ``.format`` would have been."""
        self.flow.name = "A{0}B"
        self.flow.query_task = lambda: None
        self.flow.uninstall(backend="scheduled", dry_run=False)
        self.assertIn("A{0}B", self.calls[0])


if __name__ == "__main__":
    unittest.main()
