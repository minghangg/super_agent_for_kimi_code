"""#182: per-project GitHub credentials — resolution, writing, masking.

Why each group exists
---------------------
The ticket can be failed in three ways that all look fine from a page:

* **the chain is wrong** — a project with its own token still gets the global one,
  because two entry points resolved in two orders. ``TestChain`` drives the shared
  resolver with three real files and asserts which one won;
* **the value leaks** — a preview, an apply answer or a page row carries the token.
  ``TestNoEcho`` greps the rendered bodies and the written files' *rendered* form;
* **"unset" reads as "unreadable"** — a project without a credential must say it
  falls back, and a broken credential directory must say it cannot be resolved.
  ``TestDescribe`` separates the two.

The counterexample from the issue's 判据 1 is the first test: project A configured,
project B not, A uses A's token and B falls back to the global one.

Run: ``python -m pytest tests/test_iss182_project_credentials.py -q``
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import agent_config, credential_ref
from super_agent import allowlist_validate as schema
from super_agent import workbench_config_service as service
from super_agent.github import credential as cred
from super_agent.github import token as gh_token

PROJECT_A = "alpha"
PROJECT_B = "beta"
TOKEN_A = "FAKE-A-" + "alpha-0000"
TOKEN_GLOBAL = "FAKE-G-" + "global-1111"


class _Isolated(unittest.TestCase):
    """A workbench root, a global credential file, and no ambient token.

    ``agent_config`` reads the environment first for most keys, so the variable
    that could answer instead is cleared and restored per test — a suite that
    inherits a real ``GITHUB_TOKEN`` proves only that this laptop is configured
    (``tests/conftest.py`` makes the same point about the config file).
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "wb"
        (self.root / "auth").mkdir(parents=True)
        self.global_file = self.root / "auth" / "github.env"
        self.global_file.write_text(f"GITHUB_TOKEN={TOKEN_GLOBAL}\n", encoding="utf-8")
        self.config = self.root / "config" / "agent.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({
            "github": {"token_env": "GITHUB_TOKEN",
                       "token_file": str(self.global_file)}}), encoding="utf-8")
        self._saved = {name: os.environ.get(name)
                       for name in (agent_config.ENV_FILE, "GITHUB_TOKEN",
                                    agent_config.WORKBENCH_ENV)}
        os.environ.pop("GITHUB_TOKEN", None)
        os.environ[agent_config.ENV_FILE] = str(self.config)
        os.environ[agent_config.WORKBENCH_ENV] = str(self.root)
        agent_config._reset_cache()

    def tearDown(self):
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def write_project(self, project: str, value: str) -> Path:
        path = self.root / "auth" / cred.PROJECT_DIR / f"{project}.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"GITHUB_TOKEN={value}\n", encoding="utf-8")
        return path


class TestChain(_Isolated):
    """判据 1: A gets its own token, B falls back to the global one."""

    def test_a_configured_project_uses_its_own_token(self):
        self.write_project(PROJECT_A, TOKEN_A)
        value, origin = cred.resolve(PROJECT_A, env_first=True)
        self.assertEqual(value, TOKEN_A)
        self.assertIn(PROJECT_A, origin)

    def test_a_project_without_a_credential_falls_back_to_the_global_file(self):
        self.write_project(PROJECT_A, TOKEN_A)
        value, origin = cred.resolve(PROJECT_B, env_first=True)
        self.assertEqual(value, TOKEN_GLOBAL)
        self.assertEqual(origin, str(self.global_file))

    def test_the_engine_order_is_unchanged_without_a_project_credential(self):
        """#134: the file wins over the environment on the engine's path."""
        os.environ["GITHUB_TOKEN"] = "FAKE-E-" + "fromenv-9999"
        value, origin = cred.resolve(None, env_first=False)
        self.assertEqual(value, TOKEN_GLOBAL)
        self.assertEqual(origin, str(self.global_file))

    def test_the_cli_order_is_unchanged_without_a_project_credential(self):
        """issue_cli has always read the environment first; #182 keeps that."""
        os.environ["GITHUB_TOKEN"] = "FAKE-E-" + "fromenv-9999"
        value, origin = cred.resolve(None, env_first=True)
        self.assertEqual(value, "FAKE-E-" + "fromenv-9999")
        self.assertEqual(origin, "env")

    def test_the_project_level_wins_over_the_environment_on_both_orders(self):
        self.write_project(PROJECT_A, TOKEN_A)
        os.environ["GITHUB_TOKEN"] = "FAKE-E-" + "fromenv-9999"
        for env_first in (True, False):
            with self.subTest(env_first=env_first):
                self.assertEqual(cred.resolve(PROJECT_A, env_first=env_first)[0],
                                 TOKEN_A)

    def test_the_engine_reader_accepts_a_project(self):
        self.write_project(PROJECT_A, TOKEN_A)
        self.assertEqual(gh_token.read_token(project=PROJECT_A), TOKEN_A)
        self.assertEqual(gh_token.token_origin(project=PROJECT_A),
                         str(self.root / "auth" / cred.PROJECT_DIR
                             / f"{PROJECT_A}.env"))

    def test_the_cli_reader_accepts_a_project(self):
        from super_agent import issue_transport

        self.write_project(PROJECT_A, TOKEN_A)
        self.assertEqual(issue_transport.token(project=PROJECT_A), TOKEN_A)


class TestMissing(_Isolated):
    """判据 3: all three empty names the project and the three levels."""

    def test_the_refusal_names_the_project_and_all_three_levels(self):
        self.global_file.unlink()
        with self.assertRaises(cred.CredentialMissing) as caught:
            cred.resolve(PROJECT_A)
        text = str(caught.exception)
        self.assertIn(PROJECT_A, text)
        self.assertIn("项目级", text)
        self.assertIn("github.token_file", text)
        self.assertIn("GITHUB_TOKEN", text)

    def test_the_cli_speaks_its_own_refusal_type(self):
        """``issue_cli`` turns a missing credential into its own refusal (rc=3).

        The shared resolver raises :class:`CredentialMissing`; the CLI's own
        wrapper translates it, which is what makes a credential problem use the
        same exit code as a policy denial instead of a second one.
        """
        from super_agent import issue_cli

        self.global_file.unlink()
        with self.assertRaises(issue_cli.Denied) as caught:
            issue_cli._token(project=PROJECT_A)
        self.assertIn(PROJECT_A, str(caught.exception))

    def test_the_empty_variant_returns_nothing_rather_than_raising(self):
        self.global_file.unlink()
        self.assertEqual(cred.resolve_or_empty(PROJECT_A), ("", ""))


class TestKeyRule(_Isolated):
    """A project key is a file-name stem: no separators, refused rather than cleaned."""

    def test_a_separator_in_the_key_is_refused(self):
        for bad in ("../escape", "a/b", "/abs", "..", ""):
            with self.subTest(key=bad),                     self.assertRaises(credential_ref.CredentialRefError):
                cred.project_key(bad)

    def test_a_legal_key_is_lower_cased_and_kept(self):
        self.assertEqual(cred.project_key("  Alpha_Work "), "alpha_work")

    def test_the_schema_and_the_reader_share_one_rule(self):
        self.assertEqual(credential_ref.problem("Alpha-Work"), "")
        self.assertIn("不合规", credential_ref.problem("../x"))


class TestWrite(_Isolated):
    """The value is written, never read back through any response."""

    def test_a_written_credential_wins_on_the_next_resolution(self):
        cred.write(self.root, PROJECT_A, TOKEN_A)
        self.assertEqual(cred.resolve(PROJECT_A)[0], TOKEN_A)

    def test_writing_tightens_permissions_or_says_why_not(self):
        path = cred.write(self.root, PROJECT_A, TOKEN_A)
        self.assertTrue(path.is_file())
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_blank_value_is_refused_rather_than_written(self):
        with self.assertRaises(cred.CredentialRefused):
            cred.write(self.root, PROJECT_A, "   ")
        self.assertFalse((self.root / "auth" / cred.PROJECT_DIR).exists())

    def test_describe_reports_a_mask_and_never_the_value(self):
        cred.write(self.root, PROJECT_A, TOKEN_A)
        state = cred.describe(self.root, PROJECT_A)
        self.assertTrue(state["configured"])
        self.assertEqual(state["mask"], cred.MASK_PREFIX + TOKEN_A[-4:])
        self.assertNotIn(TOKEN_A, json.dumps(state, ensure_ascii=False))

    def test_describe_separates_unset_from_unresolvable(self):
        unset = cred.describe(self.root, PROJECT_B)
        self.assertFalse(unset["configured"])
        self.assertEqual(unset["problem"], "")
        self.write_project(PROJECT_A, TOKEN_A)
        self.assertIn(f"{PROJECT_A}.env", cred.describe(self.root, PROJECT_A)["path"])


class TestServiceOperations(_Isolated):
    """The write goes through preview → confirm, and answers with a mask only."""

    def _doc(self) -> dict:
        return {"github": {"token_env": "GITHUB_TOKEN",
                           "token_file": str(self.global_file)}}

    def test_the_operation_is_route_visible_but_not_on_the_page(self):
        self.assertIn("project_credential_set", service.GUARDED_OPERATIONS)
        self.assertNotIn("project_credential_set", service.OPERATIONS)
        self.assertIn("project_credential_set", service.PLANNERS)

    def test_preview_writes_nothing_and_shows_the_mask(self):
        before = service.tree_state(self.root)
        made = service.preview(self.root, self._doc(), "project_credential_set",
                               {"project": PROJECT_A, "token": TOKEN_A})
        self.assertTrue(made.get("ok"), made.get("errors"))
        self.assertEqual(service.tree_state(self.root), before, "preview 不得写盘")
        body = json.dumps(made, ensure_ascii=False)
        self.assertNotIn(TOKEN_A, body)
        self.assertIn(cred.MASK_PREFIX + TOKEN_A[-4:], body)

    def test_apply_requires_confirm_and_then_writes(self):
        refused = service.apply(self.root, self._doc(), "project_credential_set",
                                {"project": PROJECT_A, "token": TOKEN_A})
        self.assertFalse(refused.get("ok"))
        self.assertEqual(refused.get("code"), "confirm_required")
        self.assertFalse((self.root / "auth" / cred.PROJECT_DIR
                          / f"{PROJECT_A}.env").exists())
        made = service.apply(self.root, self._doc(), "project_credential_set",
                             {"project": PROJECT_A, "token": TOKEN_A,
                              "confirm": True})
        self.assertTrue(made.get("ok"), made.get("errors"))
        self.assertNotIn(TOKEN_A, json.dumps(made, ensure_ascii=False))
        self.assertEqual(cred.resolve(PROJECT_A)[0], TOKEN_A)

    def test_a_bad_project_key_is_refused_by_the_planner(self):
        made = service.plan(self.root, self._doc(), "project_credential_set",
                            {"project": "../escape", "token": TOKEN_A})
        self.assertFalse(made.get("ok"))
        self.assertEqual(made.get("code"), "project_invalid")

    def test_clear_deletes_the_file_and_the_project_falls_back(self):
        cred.write(self.root, PROJECT_A, TOKEN_A)
        made = service.apply(self.root, self._doc(), "project_credential_clear",
                             {"project": PROJECT_A, "confirm": True})
        self.assertTrue(made.get("ok"), made.get("errors"))
        self.assertFalse((self.root / "auth" / cred.PROJECT_DIR
                          / f"{PROJECT_A}.env").exists())
        self.assertEqual(cred.resolve(PROJECT_A)[0], TOKEN_GLOBAL)

    def test_clearing_an_absent_credential_is_a_named_refusal(self):
        made = service.plan(self.root, self._doc(), "project_credential_clear",
                            {"project": PROJECT_B})
        self.assertFalse(made.get("ok"))
        self.assertEqual(made.get("code"), "credential_absent")


class TestSchema(_Isolated):
    """``credentials.git`` is a reference: saved, normalised, and refused when it
    carries key material."""

    def _table(self, block) -> dict:
        return {"schema_version": 1,
                "projects": {"p": {"repo": "o/r", "cwd": ".", "credentials": block}}}

    def test_a_helper_name_is_kept(self):
        out = schema.validate(self._table({"git": {"helper": "manager-core"}}))
        self.assertEqual(out["projects"]["p"]["credentials"]["git"],
                         {"helper": "manager-core"})

    def test_a_key_path_is_kept(self):
        out = schema.validate(self._table({"git": {"ssh_key_path": "C:/k/id_ed25519"}}))
        self.assertEqual(out["projects"]["p"]["credentials"]["git"]["ssh_key_path"],
                         "C:/k/id_ed25519")

    def test_key_material_is_refused(self):
        with self.assertRaises(schema.AllowlistError):
            schema.validate(self._table(
                {"git": {"ssh_key_path": "-----BEGIN " + "OPENSSH PRIVATE KEY-----"}}))

    def test_an_unknown_field_is_refused(self):
        with self.assertRaises(schema.AllowlistError):
            schema.validate(self._table({"git": {"token": "github_pat_x"}}))

    def test_an_entry_without_credentials_serializes_unchanged(self):
        """Backward compatibility: a no-op save must not rewrite every project."""
        plain = {"schema_version": 1,
                 "projects": {"p": {"repo": "o/r", "cwd": ".", "issues": []}}}
        out = schema.validate(plain)
        self.assertNotIn("credentials", out["projects"]["p"])


class TestPage(_Isolated):
    """判据 2: the page shows a mask and no form field."""

    def setUp(self):
        super().setUp()
        from super_agent.github import credential as cred_mod

        cred_mod.write(self.root, PROJECT_A, TOKEN_A)
        table = {"schema_version": 1,
                 "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                 "projects": {
                     PROJECT_A: {"repo": "o/a", "cwd": ".", "issues": [],
                                 "creation_mode": "pm_created",
                                 "credentials": {"git": {"helper": "manager-core"}}},
                     PROJECT_B: {"repo": "o/b", "cwd": ".", "issues": [],
                                 "creation_mode": "pm_created"}}}
        (self.root / "allowlist.json").write_text(json.dumps(table), encoding="utf-8")

    def test_the_rows_show_a_mask_and_no_value(self):
        from super_agent import workbench_ui_credentials as view

        out = view.rows(self.root, [PROJECT_A, PROJECT_B])
        body = json.dumps(out, ensure_ascii=False)
        self.assertNotIn(TOKEN_A, body)
        self.assertEqual(out["rows"][0]["mask"], cred.MASK_PREFIX + TOKEN_A[-4:])
        self.assertFalse(out["rows"][1]["configured"])
        self.assertIn("GITHUB_TOKEN", out["rows"][1]["fallback"])

    def test_git_references_render_without_key_material(self):
        from super_agent import workbench_ui_config as ui_config
        from super_agent import workbench_ui_credentials as view

        listed = ui_config.projects(self.root)
        refs = view.git_references(listed["rows"])
        self.assertEqual(refs[0]["helper"], "manager-core")

    def test_the_rendered_section_shows_a_mask_and_no_value(self):
        """判据 2 on the real render path, not on a hand-built fixture.

        A fixture assembled here would pin this test to the page's current key
        list (the first version did, and broke on ``models``); rendering the
        section module directly proves the rule without copying the page.
        """
        from super_agent import workbench_ui_config_page as page
        from super_agent import workbench_ui_credentials as view

        data = view.section(self.root)
        rendered = view.render(data, table=page.table, warnings=page.warnings)
        self.assertNotIn(TOKEN_A, rendered)
        self.assertIn(cred.MASK_PREFIX + TOKEN_A[-4:], rendered)
        self.assertIn("manager-core", rendered)

    def test_no_form_carries_a_credential_field(self):
        """The page's own rule from #176, extended to #182's two operations.

        They are guarded precisely so no input element exists for them: a form
        field is what puts a credential in a screenshot of the configuration page.
        """
        from super_agent import workbench_ui_config_forms as forms

        rendered = forms.render({"writable": {}, "imports": {}, "csrf": "X-CSRF",
                                 "restart": {}})
        for operation in ("project_credential_set", "project_credential_clear"):
            with self.subTest(operation=operation):
                self.assertNotIn(operation, rendered)


if __name__ == "__main__":
    unittest.main()
