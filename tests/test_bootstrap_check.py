"""``python -m super_agent.bootstrap check``: read-only, and accurate when short.

Two promises, and each has a test that a "helpful" implementation would break:

* **creates nothing** - no Issue, no session, no file, not even the allowlist's
  ``.last-good`` cache. A check that writes cannot be run on a clean machine to
  find out what is missing.
* **says what is missing, with a fix** - a missing model, credential or root is
  a named failure row, never a silent pass and never a traceback.

The same implementation serves a public fresh root and an existing LWA
deployment: it verifies, and it does not rewrite a value already chosen.

Run: ``python -m pytest tests/test_bootstrap_check.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, bootstrap, bootstrap_check

ROOT_ENV = agent_config.WORKBENCH_ENV


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "wb"
        self._saved = {k: os.environ.get(k) for k in (
            ROOT_ENV, agent_config.ENV_FILE,
            "SAFKC_ALLOWLIST", "KIMI_CODE_CONFIG_FILE")}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config.set_root_override(None)
        agent_config._reset_cache()
        self._init()

    def tearDown(self) -> None:
        agent_config.set_root_override(None)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def _init(self) -> None:
        from super_agent import cli
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = cli.main(["init", "--root", str(self.root)])
        self.assertEqual(rc, 0)
        os.environ[ROOT_ENV] = str(self.root)
        agent_config._reset_cache()

    def snapshot(self) -> set[str]:
        return {str(p) for p in self.root.rglob("*")}

    def run_cli(self, argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bootstrap.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def rows(self, report: dict) -> dict:
        return {row["name"]: row for row in report["checks"]}


class CheckCreatesNothing(Base):
    def test_a_run_leaves_the_root_byte_for_byte_the_same(self):
        before = self.snapshot()
        rc, _out, _err = self.run_cli(["check", "--json"])
        self.assertIn(rc, (0, 1))
        self.assertEqual(self.snapshot(), before,
                         "check must not create or touch a file")

    def test_no_last_good_cache_is_written(self):
        (self.root / "allowlist.json").write_text(json.dumps({
            "schema_version": 1, "projects": {"demo": {"repo": "o/r", "cwd": str(self.root)}}}),
            encoding="utf-8")
        before = self.snapshot()
        self.run_cli(["check", "--json"])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / "allowlist.json.last-good").exists())

    def test_it_never_creates_a_session_or_issue(self):
        calls = []
        from super_agent import issue_cli
        saved = getattr(issue_cli, "comment", None)
        issue_cli.comment = lambda *a, **k: calls.append(1)
        try:
            self.run_cli(["check", "--json"])
        finally:
            if saved is not None:
                issue_cli.comment = saved
            else:
                del issue_cli.comment
        self.assertEqual(calls, [])


class CheckReportsWhatIsMissing(Base):
    def test_a_fresh_root_passes_the_root_checks(self):
        report = bootstrap_check.run_checks()
        rows = self.rows(report)
        for name in ("interpreter", "workbench", "rules", "session-root",
                     "runtime-root", "allowlist"):
            self.assertTrue(rows[name]["ok"], rows[name]["detail"])

    def test_missing_session_root_is_a_named_failure(self):
        cfg = self.root / "config" / "agent.json"
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        doc.pop("agent", None)
        cfg.write_text(json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()
        row = self.rows(bootstrap_check.run_checks())["session-root"]
        self.assertFalse(row["ok"])
        self.assertIn("agent.session_root", row["detail"])
        self.assertTrue(row["fix"])

    def test_missing_models_are_reported_not_raised(self):
        row = self.rows(bootstrap_check.run_checks())["models"]
        self.assertFalse(row["ok"])
        self.assertIn("模型画像表", row["detail"])

    def test_missing_credential_names_the_project_and_the_fix(self):
        row = self.rows(bootstrap_check.run_checks(project="demo"))["credential"]
        self.assertFalse(row["ok"])
        self.assertIn("demo", row["detail"])
        self.assertTrue(row["fix"])

    def test_an_unknown_project_is_a_failure(self):
        row = self.rows(bootstrap_check.run_checks(
            project="nope", cwd=str(self.base)))["project"]
        self.assertFalse(row["ok"])
        self.assertIn("不在项目表", row["detail"])

    def test_a_cwd_that_is_not_a_git_repo_is_a_failure(self):
        (self.root / "allowlist.json").write_text(json.dumps({
            "schema_version": 1, "projects": {"demo": {"repo": "o/r", "cwd": str(self.root)}}}),
            encoding="utf-8")
        agent_config._reset_cache()
        plain = self.base / "plain"
        plain.mkdir()
        row = self.rows(bootstrap_check.run_checks(
            project="demo", cwd=str(plain)))["project"]
        self.assertFalse(row["ok"])
        self.assertIn("git", row["detail"])


class CheckNeverPrintsAToken(Base):
    def test_a_configured_token_appears_only_as_a_mask(self):
        auth = self.root / "auth" / "projects"
        auth.mkdir(parents=True, exist_ok=True)
        cfg = self.root / "config" / "agent.json"
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        doc["github"] = {"project_credentials_dir": str(auth)}
        cfg.write_text(json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()
        secret = "ghp_" + "SUPERSECRETVALUE1234"
        (auth / "demo.env").write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        _rc, out, err = self.run_cli(["check", "--project", "demo", "--json"])
        text = out + err
        self.assertNotIn(secret, text)
        self.assertIn("****1234", text)


class RunIsExplicitlyNotTheFinishLine(Base):
    def test_run_needs_an_explicit_repo_before_it_writes(self):
        """The real chain runs now, but only against a repository you name."""
        rc, out, err = self.run_cli(["run", "--confirm"])
        self.assertEqual(rc, 2)
        self.assertIn("--repo", err)
        self.assertNotIn("observe", out)

    def test_the_cli_help_names_both_stages(self):
        out = subprocess.run([sys.executable, "-m", "super_agent.bootstrap",
                              "--help"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("check", out.stdout)
        self.assertIn("run", out.stdout)


class ExitCodeFollowsTheVerdict(Base):
    def test_a_failing_check_exits_one(self):
        rc, out, _err = self.run_cli(["check"])
        self.assertEqual(rc, 1)
        self.assertIn("result:", out)

    def test_json_is_one_object(self):
        rc, out, _err = self.run_cli(["check", "--json"])
        self.assertIn(rc, (0, 1))
        report = json.loads(out)
        self.assertIn("checks", report)
        self.assertIn("ok", report)


class CheckHonoursRootFlagInACleanProcess(Base):
    """#P0-3: ``bootstrap check --root <r>`` resolves the root without the env.

    Measured before the fix: a clean environment (no ``$SAFKC_WORKBENCH``)
    exited rc=2 with "工作台根未解析", although ``--help`` says ``--root`` is
    the root for this command.
    """

    def _clean(self) -> dict:
        return {k: v for k, v in os.environ.items()
                if k not in (ROOT_ENV, agent_config.ENV_FILE, "SAFKC_ALLOWLIST")}

    def test_check_with_root_flag_reports_the_root(self):
        out = subprocess.run(
            [sys.executable, "-m", "super_agent.bootstrap", "check",
             "--root", str(self.root)],
            check=False, capture_output=True, text=True, encoding="utf-8",
            errors="replace",
            cwd=str(Path(__file__).resolve().parents[1]), env=self._clean())
        self.assertNotEqual(out.returncode, 2, out.stderr)
        workbench = [line for line in out.stdout.splitlines()
                     if "] workbench" in line]
        self.assertTrue(workbench, out.stdout)
        self.assertIn("[OK", workbench[0])
        self.assertIn("source=argument", workbench[0])
        self.assertIn(str(self.root.resolve()), workbench[0])

    def test_session_root_passes_with_only_the_root_variable(self):
        env = {k: v for k, v in os.environ.items()
               if k not in (agent_config.ENV_FILE, "SAFKC_ALLOWLIST")}
        env[ROOT_ENV] = str(self.root)
        out = subprocess.run(
            [sys.executable, "-m", "super_agent.bootstrap", "check", "--json"],
            check=False, capture_output=True, text=True, encoding="utf-8",
            errors="replace",
            cwd=str(Path(__file__).resolve().parents[1]), env=env)
        rows = {row["name"]: row for row in json.loads(out.stdout)["checks"]}
        self.assertTrue(rows["session-root"]["ok"], rows["session-root"])
        self.assertTrue(rows["workbench"]["ok"], rows["workbench"])
        self.assertEqual(rows["workbench"]["detail"].count("source=env"), 1)


if __name__ == "__main__":
    unittest.main()
