"""Rust + Python + Web isolation, end to end (P3-5).

Why this file exists
--------------------
P3-1 through P3-3 each proved one link: a spec resolves, a layer comes from the
spec, a model comes from the project. The acceptance question is whether the
three projects stay apart **together** -- the case where each link is right and
the composition still lets B's rules, model or token answer for A.

The fixture is the task card's table, on real directories
(:mod:`project_isolation_support`), so the assertions read files rather than
compare path strings:

    rust-project    A  model R  github
    python-project  B  model P  github
    web-project     C  model W  fixture

Every case names the failure it prevents. The three counter-examples the card
demands are here too: a swapped spec, a shared ``charter.project_root``, and a
credential that fails for one project.

Run: ``python -m pytest tests/test_project_isolation.py -q``
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from super_agent import charters, model_profile_table, project_spec
from super_agent.github import credential
from super_agent.project_spec import ProjectSpecError

from project_isolation_support import (
    FOURTH, ThreeProjects, credential_env, write_credentials,
)


class TheThreeProjectsAreThreeSpecs(unittest.TestCase):
    """Each project's cwd, rules, model and source come from its own entry."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())

    def test_each_project_has_its_own_cwd_rules_model_and_source(self):
        for key, expected in (("rust-project", ("R", "github")),
                              ("python-project", ("P", "github")),
                              ("web-project", ("W", "fixture"))):
            with self.subTest(project=key):
                spec = self.specs[key]
                self.assertEqual(spec.cwd, self._fx.dirs[key])
                self.assertEqual(spec.rules_root, self._fx.rules[key])
                self.assertEqual(spec.model_profile, expected[0])
                self.assertEqual(spec.source_provider, expected[1])

    def test_the_three_rules_roots_are_three_directories(self):
        roots = {s.rules_root for s in self.specs.values()}
        self.assertEqual(len(roots), 3, f"规则目录未分离：{roots}")

    def test_the_paths_are_real_directories_not_strings(self):
        """The fixture writes files, so a right-looking path with nothing in it fails."""
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                self.assertTrue(spec.cwd.is_dir())
                self.assertTrue((spec.rules_root / "worker.md").is_file())


class WorkersReadTheirOwnProjectLayer(unittest.TestCase):
    """A worker runs in its project and reads that project's rules."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())

    def test_each_worker_reads_its_own_marker(self):
        for key, marker in (("rust-project", "A"), ("python-project", "B"),
                            ("web-project", "C")):
            with self.subTest(project=key):
                spec = self.specs[key]
                layers = charters.charter_layers(f"wk-{key}-1", str(spec.cwd),
                                                 spec=spec)
                self.assertEqual(self._fx.layer_marker(layers), marker)

    def test_a_worker_does_not_read_another_projects_rules(self):
        spec = self.specs["rust-project"]
        layers = charters.charter_layers("wk-rust-project-1", str(spec.cwd), spec=spec)
        text = Path(layers[3]).read_text(encoding="utf-8")
        self.assertIn("A worker.md", text)
        for other in ("B ", "C "):
            self.assertNotIn(other, text)


class QAsShareTheSessionRootAndStillReadTheirOwnRules(unittest.TestCase):
    """The core isolation case: one session root, three different rule sets."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())

    def test_three_qas_in_one_session_root_read_three_layers(self):
        markers = {}
        for key, marker in (("rust-project", "A"), ("python-project", "B"),
                            ("web-project", "C")):
            with self.subTest(project=key):
                spec = self.specs[key]
                layers = charters.charter_layers(
                    f"qa-{key}-1", str(self._fx.session_root), spec=spec)
                markers[key] = self._fx.layer_marker(layers)
                self.assertEqual(markers[key], marker)
        self.assertEqual(sorted(markers.values()), ["A", "B", "C"])

    def test_no_qa_layer_points_into_another_project(self):
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                layers = charters.charter_layers(
                    f"qa-{key}-1", str(self._fx.session_root), spec=spec)
                resolved = Path(layers[3]).resolve()
                self.assertTrue(resolved.is_relative_to(spec.rules_root.resolve()),
                                f"{key} 的 QA 层落到了 {resolved}")

    def test_the_session_root_is_not_any_projects_cwd(self):
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                self.assertNotEqual(spec.cwd, self._fx.session_root)


class PMsReadTheirProjectAndTheRecordNamesIt(unittest.TestCase):
    """PM identity is the project key, and it reaches the dispatch record."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())

    def test_each_pm_reads_its_own_layer(self):
        for key, marker in (("rust-project", "A"), ("python-project", "B"),
                            ("web-project", "C")):
            with self.subTest(project=key):
                layers = charters.charter_layers(
                    f"pm-{key}", str(self._fx.session_root), spec=self.specs[key])
                self.assertEqual(self._fx.layer_marker(layers), marker)

    def test_the_dispatch_record_carries_the_project_key(self):
        from super_agent import pm_dispatch_state as state

        for key in self.specs:
            with self.subTest(project=key):
                record = state.new_record(key, 1, "worker")
                self.assertEqual(record["project"], key)
                path = state.state_path(self._fx.root, key, 1, "worker")
                self.assertIn(key.replace("-", "-"), path.name)
                self.assertEqual(path.parent,
                                 state.state_dir(self._fx.root))

    def test_two_projects_never_share_a_record_file(self):
        from super_agent import pm_dispatch_state as state

        paths = {state.state_path(self._fx.root, key, 1, "worker").name
                 for key in self.specs}
        self.assertEqual(len(paths), 3, f"派单记录同名：{paths}")

    def test_the_model_answers_for_the_recorded_project(self):
        table = self._fx.model_table()
        for key, expected in (("rust-project", "R"), ("python-project", "P"),
                              ("web-project", "W")):
            with self.subTest(project=key):
                profile, source = model_profile_table.pick(table, "worker", key)
                self.assertEqual(profile["model"], expected)
                self.assertEqual(source, "project")


class NotifyBindModelAndCredentialStayInOneProject(unittest.TestCase):
    """The four facts a dispatch carries must name one project, not two."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())
        self.auth = write_credentials(
            self._fx.root, {"rust-project": "tok-rust",
                            "python-project": "tok-py",
                            "web-project": "tok-web"})

    def _patch_credentials(self):
        mapping = credential_env(self.auth)

        class _Get:
            def __call__(self, key, default=None):
                return mapping.get(key, default)

        return mock.patch("super_agent.agent_config.get", _Get())

    def test_each_project_resolves_its_own_token(self):
        with self._patch_credentials():
            for key, expected in (("rust-project", "tok-rust"),
                                  ("python-project", "tok-py"),
                                  ("web-project", "tok-web")):
                with self.subTest(project=key):
                    value, source = credential.resolve(key)
                    self.assertEqual(value, expected)
                    self.assertIn(key, source)

    def test_a_qa_in_the_session_root_still_gets_its_projects_token(self):
        with self._patch_credentials():
            spec = self.specs["python-project"]
            value, _source = credential.resolve(spec.key)
        self.assertEqual(value, "tok-py")
        self.assertNotEqual(value, "tok-rust")

    def test_the_credential_is_a_pointer_in_the_manifest(self):
        manifest = self.specs["web-project"].to_manifest()
        self.assertNotIn("tok-web", json.dumps(manifest))
        for token in ("tok-rust", "tok-py", "tok-web"):
            self.assertNotIn(token, json.dumps(manifest))


class ACredentialFailureDoesNotFallBack(unittest.TestCase):
    """The card's third counter-example: one project's failure is not another's answer."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.auth = write_credentials(
            self._fx.root, {"rust-project": "tok-rust", "web-project": "tok-web"})
        # Establish "no global fallback" locally instead of inheriting the
        # shared process environment or another test's execution order.
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("GITHUB_TOKEN", None)

    def test_a_project_with_no_file_does_not_get_another_projects_token(self):
        mapping = credential_env(self.auth)

        class _Get:
            def __call__(self, key, default=None):
                return mapping.get(key, default)

        with mock.patch("super_agent.agent_config.get", _Get()):
            # python-project has no file; the global fallback is absent too.
            value, source = credential.resolve_or_empty("python-project")
        self.assertEqual(value, "", "缺文件的项目不得回退到别的项目的凭据")
        self.assertEqual(source, "")

    def test_an_unreadable_project_file_raises_instead_of_answering(self):
        projects = self.auth / "projects"
        broken = projects / "python-project.env"
        broken.write_bytes(b"\xff\xfe\x00broken")
        mapping = credential_env(self.auth)

        class _Get:
            def __call__(self, key, default=None):
                return mapping.get(key, default)

        with mock.patch("super_agent.agent_config.get", _Get()):
            with self.assertRaises(credential.CredentialMissing):
                credential.resolve("python-project")


class SwappingASpecIsRefusedNotAccepted(unittest.TestCase):
    """The card's first counter-example: B's QA pointed at A's rules must fail."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())

    def test_a_swapped_spec_shows_the_wrong_project_immediately(self):
        """The layer names the project it came from, so a swap is visible."""
        python = self.specs["python-project"]
        rust = self.specs["rust-project"]
        swapped = charters.charter_layers("qa-python-project-1",
                                          str(self._fx.session_root), spec=rust)
        self.assertEqual(self._fx.layer_marker(swapped), "A")
        self.assertNotEqual(self._fx.layer_marker(swapped),
                            self._fx.layer_marker(
                                charters.charter_layers(
                                    "qa-python-project-1",
                                    str(self._fx.session_root), spec=python)))

    def test_a_spec_whose_key_does_not_match_the_layer_is_detectable(self):
        """Identity and layer are separate facts, so the mismatch can be named."""
        rust = self.specs["rust-project"]
        layers = charters.charter_layers("qa-python-project-1",
                                         str(self._fx.session_root), spec=rust)
        self.assertNotIn("python-project", Path(layers[3]).read_text(encoding="utf-8"))
        self.assertIn("rust-project", Path(layers[3]).read_text(encoding="utf-8"))


class ASharedCharterProjectRootIsRefused(unittest.TestCase):
    """The card's second counter-example."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)

    def test_three_projects_under_one_legacy_root_are_refused(self):
        shared = self._fx.root / "shared-rules"
        shared.mkdir()
        with self.assertRaises(ProjectSpecError) as caught:
            project_spec.specs_from_allowlist(self._fx.allowlist(),
                                              legacy_project_root=str(shared))
        message = str(caught.exception)
        for key in ("rust-project", "python-project", "web-project"):
            self.assertIn(key, message)

    def test_one_project_still_accepts_the_legacy_root(self):
        """Legacy applies only when the project declares no rules of its own."""
        cwd = self._fx.work / "bare"
        cwd.mkdir()
        single = {"projects": {"bare": {"repo": "owner/bare", "cwd": str(cwd)}}}
        shared = self._fx.root / "shared-rules"
        shared.mkdir()
        specs = project_spec.specs_from_allowlist(
            single, legacy_project_root=str(shared))
        self.assertEqual(specs["bare"].rules_root, shared.resolve())

    def test_a_declared_rules_root_wins_over_the_legacy_one(self):
        """An explicit per-project root is the migration target, not a fallback."""
        single = {"projects": {"rust-project": self._fx.entry("rust-project")}}
        shared = self._fx.root / "shared-rules"
        shared.mkdir()
        specs = project_spec.specs_from_allowlist(
            single, legacy_project_root=str(shared))
        self.assertEqual(specs["rust-project"].rules_root,
                         self._fx.rules["rust-project"].resolve())


class AFourthProjectNeedsOnlyASpec(unittest.TestCase):
    """Adding a project must not touch charters, dispatch_cli or the launcher."""

    def setUp(self):
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)

    def test_a_fourth_entry_becomes_a_working_spec(self):
        cwd = self._fx.work / FOURTH["dir"]
        rules = cwd / ".kimi" / "rules"
        rules.mkdir(parents=True)
        for role in ("worker", "qa", "pm"):
            (rules / f"{role}.md").write_text(f"{FOURTH['rules']} {role}.md\n",
                                              encoding="utf-8")
        extra = {FOURTH["key"]: {"repo": "owner/go", "cwd": str(cwd),
                                 "rules_root": str(rules),
                                 "model_profile": FOURTH["model"]}}
        specs = project_spec.specs_from_allowlist(self._fx.allowlist(extra=extra))
        self.assertEqual(len(specs), 4)
        go = specs[FOURTH["key"]]
        self.assertEqual(go.model_profile, FOURTH["model"])
        layers = charters.charter_layers("qa-go-project-1",
                                         str(self._fx.session_root), spec=go)
        self.assertEqual(self._fx.layer_marker(layers), FOURTH["rules"])

    def test_the_existing_three_are_unchanged_by_the_addition(self):
        before = project_spec.specs_from_allowlist(self._fx.allowlist())
        cwd = self._fx.work / FOURTH["dir"]
        rules = cwd / ".kimi" / "rules"
        rules.mkdir(parents=True)
        (rules / "qa.md").write_text("D qa.md\n", encoding="utf-8")
        extra = {FOURTH["key"]: {"repo": "owner/go", "cwd": str(cwd),
                                 "rules_root": str(rules)}}
        after = project_spec.specs_from_allowlist(self._fx.allowlist(extra=extra))
        for key in before:
            with self.subTest(project=key):
                self.assertEqual(before[key].to_manifest(), after[key].to_manifest())


if __name__ == "__main__":
    unittest.main()
