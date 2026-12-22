"""The model and the credential come from the declared project (P3-3).

Why this file exists
--------------------
``create_session`` used to pass one directory. The dispatcher then inferred the
project from that directory's basename, so a QA created in the shared session
root ran on the **global** model, and a project's own credential was never
named at all. Both looked healthy: the turn ran, just as somebody else.

Each case answers one rule:

* a spec's key, the role's profile and the actual execution cwd travel
  together, so the profile table answers for the declared project;
* the basename inference survives only as the old-CLI compatibility path and is
  marked ``derived`` -- a derived key never names a model or a credential;
* an explicitly wrong project key fails before a session exists;
* a project that declares no model falls back to the global profile; one that
  declares a model gets it, even from the session root.

Run: ``python -m pytest tests/test_project_model_credential.py -q``
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import model_profile_table, pm_dispatch_ops
from super_agent.project_spec import ProjectSpec

TABLE = {
    "profiles": {"worker": {"model": "global-wk", "effort": "high"},
                 "qa": {"model": "global-qa", "effort": "high"},
                 "pm": {"model": "global-pm", "effort": "high"}},
    "projects": {
        "rust-project": {"profiles": {"worker": {"model": "rust-wk", "effort": "high"}}},
        "python-project": {"profiles": {"qa": {"model": "py-qa", "effort": "high"}}},
        "web-project": {"profiles": {"pm": {"model": "web-pm", "effort": "high"}}},
    },
}


class TheProfileAnswersForTheDeclaredProject(unittest.TestCase):
    """Three projects, three roles, three models -- from the key, not the cwd."""

    def test_each_project_gets_its_own_role_model(self):
        for project, role, expected in (
                ("rust-project", "worker", "rust-wk"),
                ("python-project", "qa", "py-qa"),
                ("web-project", "pm", "web-pm")):
            with self.subTest(project=project):
                profile, source = model_profile_table.pick(TABLE, role, project)
                self.assertEqual(profile["model"], expected)
                self.assertEqual(source, "project")

    def test_a_project_without_its_own_model_falls_back_to_the_role_profile(self):
        profile, source = model_profile_table.pick(TABLE, "qa", "rust-project")
        self.assertEqual(profile["model"], "global-qa")
        self.assertEqual(source, "role")

    def test_an_explicit_unknown_project_is_refused(self):
        with self.assertRaises(model_profile_table.UnknownProject):
            model_profile_table.pick(TABLE, "qa", "no-such-project")

    def test_a_derived_key_degrades_instead_of_failing(self):
        """The old CLI path: an inferred basename is not a typo."""
        profile, source = model_profile_table.pick(
            TABLE, "qa", "session", lenient=True)
        self.assertEqual(profile["model"], "global-qa")
        self.assertEqual(source, "config")


class TheSessionCarriesTheSpecProfileAndExecutionCwd(unittest.TestCase):
    """``create_session`` names all three, so the child cannot infer any."""

    def setUp(self):
        self.spec = ProjectSpec(
            key="python-project", repo="owner/py", cwd=Path("D:/work/py"),
            rules_root=Path("D:/work/py/rules"),
            credential_ref="gh-python", model_profile="py-qa")

    def captured(self, **kwargs) -> list:
        with mock.patch.object(pm_dispatch_ops, "_run") as run:
            run.return_value = mock.Mock(
                stdout="[dispatch] activated (name=x)\nsession_id: session_abcdef0123456789abcdef\n",
                stderr="", returncode=0)
            pm_dispatch_ops.create_session("qa-python-1", "D:/sessions", **kwargs)
            return run.call_args[0][0]

    def test_the_command_carries_key_profile_and_execution_cwd(self):
        cmd = self.captured(spec=self.spec, profile="qa")
        self.assertIn("--cwd", cmd)
        self.assertEqual(cmd[cmd.index("--cwd") + 1], "D:/sessions")
        self.assertEqual(cmd[cmd.index("--project") + 1], "python-project")
        self.assertEqual(cmd[cmd.index("--profile") + 1], "qa")
        self.assertEqual(Path(cmd[cmd.index("--rules-root") + 1]),
                         Path("D:/work/py/rules"))
        self.assertEqual(cmd[cmd.index("--credential-ref") + 1], "gh-python")

    def test_the_execution_cwd_is_the_argument_not_the_spec_cwd(self):
        """A QA runs in the session root; the spec's cwd is the project's."""
        cmd = self.captured(spec=self.spec, profile="qa")
        self.assertNotEqual(cmd[cmd.index("--cwd") + 1], str(self.spec.cwd))

    def test_no_spec_and_no_profile_keeps_the_old_command_shape(self):
        cmd = self.captured()
        self.assertNotIn("--project", cmd)
        self.assertNotIn("--profile", cmd)
        self.assertNotIn("--credential-ref", cmd)


class TheCredentialComesFromTheSpec(unittest.TestCase):
    """One project's account is never answered for another's session."""

    def test_a_declared_credential_travels_as_a_pointer(self):
        spec = ProjectSpec(key="python-project", repo="owner/py",
                           cwd=Path("D:/work/py"),
                           rules_root=None, credential_ref="gh-python")
        with mock.patch.object(pm_dispatch_ops, "_run") as run:
            run.return_value = mock.Mock(
                stdout="[dispatch] activated (name=y)\nsession_id: session_abcdef0123456789abcdef\n",
                stderr="", returncode=0)
            pm_dispatch_ops.create_session("qa-python-1", "D:/sessions",
                                           spec=spec, profile="qa")
            cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--credential-ref") + 1], "gh-python")


class AWrongKeyCreatesNoSession(unittest.TestCase):
    """The task card's counter-example: fail before anything exists."""

    def test_a_spec_that_cannot_be_resolved_refuses_before_create(self):
        from super_agent import pm_dispatch_session as sess

        class Args:
            cwd = ""
            session = ""
            create = True
            activated = False
            name = ""
            no_spec = False
            timeout = 5

        class Table:
            def project(self, key):
                return {"repo": "owner/x", "cwd": "relative/not/absolute"}

        record = {"role": "qa", "project": "typo-project", "issue": 1}
        with self.assertRaises(sess.SessionRefused):
            sess.project_spec(record, Args(), lambda: Table())

    def test_an_entry_that_is_not_an_object_is_not_a_spec(self):
        from super_agent import pm_dispatch_session as sess

        class Args:
            no_spec = False

        class Table:
            def project(self, key):
                return "not-a-mapping"

        record = {"role": "qa", "project": "x", "issue": 1}
        self.assertIsNone(sess.project_spec(record, Args(), lambda: Table()))


class AWorkbenchAnchoredRulesRootResolves(unittest.TestCase):
    """#3: ``project_spec`` passes the workbench root to ``spec_from_entry``."""

    def _entry(self) -> dict:
        return {"repo": "owner/x", "cwd": tempfile.gettempdir(),
                "rules_root": {"path": "config/projects/safkc",
                               "anchor": "workbench"}}

    def _spec(self, root_patch):
        from super_agent import agent_config
        from super_agent import pm_dispatch_session as sess

        class Args:
            no_spec = False

        class Table:
            def project(self, key):
                return dict(entry)

        entry = self._entry()
        record = {"role": "pm", "project": "superagent", "issue": 3}
        with root_patch(agent_config):
            return sess.project_spec(record, Args(), lambda: Table())

    def test_a_workbench_anchored_rules_root_resolves(self):
        root = Path(tempfile.gettempdir()) / "wb"
        spec = self._spec(lambda cfg: mock.patch.object(
            cfg, "root", return_value=(root, "env")))
        self.assertEqual(spec.rules_root,
                         (root / "config" / "projects" / "safkc").resolve())

    def test_a_missing_workbench_root_still_refuses_clearly(self):
        from super_agent import pm_dispatch_session as sess

        def missing(cfg):
            return mock.patch.object(
                cfg, "root", side_effect=cfg.WorkbenchRootMissing("no root"))

        with self.assertRaises(sess.SessionRefused):
            self._spec(missing)


if __name__ == "__main__":
    unittest.main()
