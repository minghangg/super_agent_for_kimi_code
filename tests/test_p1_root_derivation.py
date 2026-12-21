"""One root variable derives config, allowlist and state (#P1-1).

The acceptance is a single root, not three exported variables:

* ``init --root <any root>`` writes ``<root>/config/agent.json`` with
  ``agent.session_root = "sessions"`` and creates ``<root>/sessions``;
* with only ``SAFKC_WORKBENCH=<root>``, ``inspect`` and a round read that root's
  config, allowlist and ``data/``;
* ``--root`` for one command has the same effect without exporting anything;
* a relative ``agent.session_root`` is anchored at the workbench root, never at
  the caller's cwd -- the counterexample is a dispatcher run from a project
  checkout, or from a sibling project directory beside the workbench root;
* the pre-#81 ``new_workbench/config/agent.json`` path still works.

Run: ``python -m pytest tests/test_p1_root_derivation.py -q``
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import pytest

from super_agent import agent_config, cli, session_root, workbench_onboarding

ROOT_ENV = workbench_onboarding.ROOT_ENV
CONFIG_ENV = workbench_onboarding.CONFIG_ENV
ALLOWLIST_ENV = workbench_onboarding.ALLOWLIST_ENV


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "mywork"
        self._cwd = os.getcwd()
        self._saved = {k: os.environ.get(k) for k in
                       (ROOT_ENV, CONFIG_ENV, ALLOWLIST_ENV)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self) -> None:
        os.chdir(self._cwd)
        agent_config.set_root_override(None)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def init(self, *extra) -> int:
        return cli.main(["init", "--root", str(self.root), *extra])

    def chdir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        os.chdir(path)


class InitWritesOneRoot(Base):
    def test_init_writes_session_root_and_sessions_dir(self):
        self.assertEqual(self.init(), 0)
        doc = json.loads((self.root / "config" / "agent.json").read_text("utf-8"))
        self.assertEqual(doc["agent"]["session_root"], "sessions")
        self.assertEqual(doc["paths"]["state_dir"], "data")
        self.assertTrue((self.root / "sessions").is_dir())
        self.assertTrue((self.root / "data").is_dir())


class OneVariableDerivesEverything(Base):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.init(), 0)
        # A different allowlist than the checkout example, so "which file" is
        # observable: the root's own table, not the repo's.
        (self.root / "allowlist.json").write_text(json.dumps({
            "schema_version": 1, "projects": {"mywork": "owner/mywork"}}),
            encoding="utf-8")
        os.environ[ROOT_ENV] = str(self.root)
        agent_config._reset_cache()

    def test_config_path_is_under_the_root(self):
        self.assertEqual(agent_config.config_path(),
                         (self.root / "config" / "agent.json").resolve())

    def test_allowlist_defaults_to_the_root(self):
        self.assertEqual(Path(agent_config.allowlist_file()),
                         (self.root / "allowlist.json").resolve())

    def test_state_dir_defaults_to_root_data(self):
        self.assertEqual(Path(agent_config.state_dir()),
                         (self.root / "data").resolve())

    def test_inspect_reports_the_root_paths(self):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["inspect", "--json"])
        self.assertEqual(rc, 0, err.getvalue())
        evidence = json.loads(out.getvalue())["evidence"]
        self.assertEqual(Path(evidence["root"]), self.root.resolve())
        self.assertEqual(Path(evidence["config_path"]),
                         (self.root / "config" / "agent.json").resolve())

    def test_explicit_variables_still_win(self):
        other = self.base / "elsewhere" / "agent.json"
        other.parent.mkdir(parents=True)
        other.write_text("{}", encoding="utf-8")
        os.environ[CONFIG_ENV] = str(other)
        agent_config._reset_cache()
        self.assertEqual(agent_config.config_path(), other.resolve())


class RootFlagIsThisCommandOnly(Base):
    """``--root`` behaves like the variable for one command, and no longer."""

    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.init(), 0)

    def test_top_level_root_derives_without_exporting(self):
        self.assertIsNone(os.environ.get(ROOT_ENV))
        rc = cli.main(["--root", str(self.root), "inspect", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(agent_config.config_path(),
                         (self.root / "config" / "agent.json").resolve())

    def test_root_override_does_not_survive_the_command(self):
        cli.main(["--root", str(self.root), "inspect", "--json"])
        agent_config.set_root_override(None)
        self.assertNotEqual(agent_config.config_path(),
                            (self.root / "config" / "agent.json").resolve())

    def test_subcommand_root_also_derives(self):
        rc = cli.main(["inspect", "--root", str(self.root), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(agent_config.config_path(),
                         (self.root / "config" / "agent.json").resolve())


class SessionRootAnchorsAtTheRoot(Base):
    """The counterexample: a relative value must not follow the caller's cwd."""

    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.init(), 0)
        os.environ[ROOT_ENV] = str(self.root)
        agent_config._reset_cache()

    def test_relative_session_root_is_under_the_workbench(self):
        self.assertEqual(Path(session_root.session_root()),
                         (self.root / "sessions").resolve())

    def test_it_does_not_move_with_the_caller_cwd(self):
        elsewhere = self.base / "github" / "mywork"
        self.chdir(elsewhere)
        self.assertNotEqual(Path.cwd(), self.root)
        self.assertEqual(Path(session_root.session_root()),
                         (self.root / "sessions").resolve())
        self.assertFalse((elsewhere / "sessions").exists())

    def test_a_sibling_directory_is_not_joined_onto_the_root(self):
        # The workbench root and a sibling project directory must stay separate:
        # no name-based inference between them.
        sibling = self.base / "github" / "mywork"
        self.chdir(sibling)
        resolved = Path(session_root.session_root())
        self.assertEqual(resolved, (self.root / "sessions").resolve())
        self.assertNotIn(str(sibling), str(resolved))

    def test_absolute_session_root_is_unchanged(self):
        absolute = self.base / "absolute-sessions"
        doc_path = self.root / "config" / "agent.json"
        doc = json.loads(doc_path.read_text("utf-8"))
        doc["agent"]["session_root"] = str(absolute)
        doc_path.write_text(json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()
        self.assertEqual(Path(session_root.session_root()), absolute.resolve())

    def test_a_posix_absolute_keeps_its_word_form_on_any_platform(self):
        """``/declared/runners`` is absolute by form, even where it has no drive.

        On Windows ``Path("/declared/runners").is_absolute()`` is False, so a
        ``Path.is_absolute`` check re-rooted the value on this machine's drive
        (``D:/declared/runners``) -- a declared absolute silently became a
        different directory. The value must come back as written.
        """
        for declared in ("/declared/runners", "/srv/safkc/sessions"):
            with self.subTest(declared=declared):
                doc_path = self.root / "config" / "agent.json"
                doc = json.loads(doc_path.read_text("utf-8"))
                doc["agent"]["session_root"] = declared
                doc_path.write_text(json.dumps(doc), encoding="utf-8")
                agent_config._reset_cache()
                self.chdir(self.base / "github" / "mywork")
                self.assertEqual(session_root.session_root(), declared)
                self.assertEqual(session_root.resolve("session"), declared)

    def test_a_drive_absolute_is_unchanged(self):
        declared = "C:/declared/runners"
        doc_path = self.root / "config" / "agent.json"
        doc = json.loads(doc_path.read_text("utf-8"))
        doc["agent"]["session_root"] = declared
        doc_path.write_text(json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()
        self.chdir(self.base / "github" / "mywork")
        self.assertEqual(session_root.session_root(), declared)

    def test_a_unc_path_is_unchanged(self):
        declared = "//server/share/runners"
        doc_path = self.root / "config" / "agent.json"
        doc = json.loads(doc_path.read_text("utf-8"))
        doc["agent"]["session_root"] = declared
        doc_path.write_text(json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()
        self.assertEqual(session_root.session_root(), declared)

    def test_a_plain_relative_name_is_still_anchored(self):
        for declared in ("sessions", "./runners", "runners/sub"):
            with self.subTest(declared=declared):
                doc_path = self.root / "config" / "agent.json"
                doc = json.loads(doc_path.read_text("utf-8"))
                doc["agent"]["session_root"] = declared
                doc_path.write_text(json.dumps(doc), encoding="utf-8")
                agent_config._reset_cache()
                self.chdir(self.base / "elsewhere")
                self.assertEqual(Path(session_root.session_root()),
                                 (self.root / declared).resolve())

    def test_resolve_keyword_uses_the_anchored_value(self):
        self.chdir(self.base / "github" / "mywork")
        self.assertEqual(Path(session_root.resolve("session")),
                         (self.root / "sessions").resolve())


class LegacyCheckoutPathStillWorks(Base):
    def test_no_root_and_no_env_keeps_the_checkout_path(self):
        self.assertIsNone(os.environ.get(ROOT_ENV))
        agent_config.set_root_override(None)
        self.assertEqual(agent_config.config_path(),
                         (agent_config.CHECKOUT / "new_workbench" / "config"
                          / "agent.json").resolve())


class FreshProcessDerivesFromOneVariable(Base):
    """#P1-1 regression, measured in a **new process** (#P0-1).

    The in-process cases above pass partly because ``cli.main(["init", ...])``
    leaves ``_ROOT_OVERRIDE`` behind, so ``config_path()`` answers from the
    leftover override. A fresh process has no override; only the variable is
    set. That is the real newcomer path.
    """

    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.init(), 0)

    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items()
               if k not in (CONFIG_ENV, ALLOWLIST_ENV)}
        env[ROOT_ENV] = str(self.root)
        return env

    def _run(self, argv):
        import subprocess
        import sys

        return subprocess.run(
            [sys.executable, *argv], check=False, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            cwd=str(Path(__file__).resolve().parents[1]),
            env=self._env())

    def test_config_path_is_under_the_root_in_a_new_process(self):
        out = self._run(["-c", ("from super_agent import agent_config; "
                                "print(agent_config.config_path())")])
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(Path(out.stdout.strip()).resolve(),
                         (self.root / "config" / "agent.json").resolve())

    def test_doctor_paths_line_names_the_root_config(self):
        out = self._run(["-m", "super_agent.cli", "doctor", "--source", "none"])
        self.assertIn("config=", out.stdout)
        paths = [line for line in out.stdout.splitlines()
                 if line.startswith("paths")]
        self.assertTrue(paths, out.stdout)
        self.assertIn(str(self.root.resolve()), paths[0])
        self.assertNotIn("new_workbench", paths[0])


class OnboardingPrintsTheActualPaths(Base):
    def test_resolved_paths_honours_an_explicit_override(self):
        explicit = str(self.base / "custom" / "agent.json")
        table = dict(workbench_onboarding.resolved_paths(
            self.root, environ={CONFIG_ENV: explicit}))
        self.assertEqual(table[CONFIG_ENV], explicit)
        self.assertEqual(Path(table[ALLOWLIST_ENV]),
                         (self.root / "allowlist.json").resolve())

    def test_exports_module_prints_name_equals_value(self):
        import subprocess
        import sys

        out = subprocess.run(
            [sys.executable, "-m", "super_agent.workbench_onboarding",
             "--exports", str(self.root)],
            capture_output=True, text=True,
            env={**os.environ, "SAFKC_AGENT_CONFIG": "",
                 "SAFKC_ALLOWLIST": "", ROOT_ENV: ""})
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = dict(line.split("=", 1) for line in out.stdout.splitlines() if line)
        self.assertEqual(Path(lines[CONFIG_ENV]),
                         (self.root / "config" / "agent.json"))
        self.assertEqual(Path(lines[ALLOWLIST_ENV]),
                         (self.root / "allowlist.json"))


if __name__ == "__main__":
    unittest.main()

#: ``os.chdir`` is process-wide: the lock in conftest.py serialises these.
pytestmark = pytest.mark.chdir
