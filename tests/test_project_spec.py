"""One project, one resolved spec (P3-1).

Why this file exists
--------------------
A project's directory, rules, model and source used to be assembled by several
callers from the same allowlist dictionary, each with its own default. The
answers could disagree, and the disagreement was invisible: a QA reading another
project's rules looks exactly like a QA with no rules.

Each case below answers one of the four rules the shape encodes:

* three projects get three different cwd/rules/source/model;
* two projects in one cwd without distinct ``rules_root`` are refused, naming
  both keys;
* one legacy ``charter.project_root`` covers one project and is refused for
  several;
* the spec serialises to public fields and the credential is a pointer.

Run: ``python -m pytest tests/test_project_spec.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from super_agent import allowlist_validate, project_spec
from super_agent.project_spec import ProjectSpecError


class Fixture(unittest.TestCase):
    """Three projects on real directories, with Windows-style paths on Windows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.workbench = self.root / "workbench"
        self.workbench.mkdir()
        self.dirs = {}
        for name in ("rust", "py", "web", "shared"):
            path = self.root / name
            (path / ".kimi" / "rules").mkdir(parents=True)
            self.dirs[name] = path

    def entry(self, name: str, **extra) -> dict:
        entry = {"repo": f"owner/{name}", "cwd": str(self.dirs[name])}
        entry.update(extra)
        return entry

    def three(self) -> dict:
        return {"projects": {
            "rust-project": self.entry("rust", model_profile="R"),
            "python-project": self.entry("py", model_profile="P"),
            "web-project": self.entry(
                "web", model_profile="W",
                source={"provider": "fixture", "options": {"dir": "web-fixtures"}}),
        }}


class ThreeProjectsAreThreeSpecs(Fixture):
    """The task card's acceptance case."""

    def test_each_project_gets_its_own_cwd_rules_source_and_model(self):
        specs = project_spec.specs_from_allowlist(self.three(), workbench_root=self.workbench)
        self.assertEqual(sorted(specs), ["python-project", "rust-project", "web-project"])
        rules = {s.key: s.rules_root for s in specs.values()}
        self.assertEqual(len(set(rules.values())), 3, f"rules 未分离：{rules}")
        self.assertEqual(len({s.cwd for s in specs.values()}), 3)
        self.assertEqual(specs["rust-project"].model_profile, "R")
        self.assertEqual(specs["python-project"].model_profile, "P")
        self.assertEqual(specs["web-project"].source_provider, "fixture")
        self.assertEqual(specs["web-project"].source_options, {"dir": "web-fixtures"})
        self.assertEqual(specs["rust-project"].source_provider, "github")
        self.assertEqual(specs["rust-project"].source_options, {})

    def test_the_default_rules_root_is_the_projects_own_dot_kimi(self):
        spec = project_spec.spec_from_entry("rust-project", self.entry("rust"))
        self.assertEqual(spec.rules_root, (self.dirs["rust"] / ".kimi" / "rules").resolve())

    def test_a_project_without_a_rules_directory_has_no_layer_not_an_error(self):
        plain = self.root / "plain"
        plain.mkdir()
        spec = project_spec.spec_from_entry("plain", {"repo": "o/plain", "cwd": str(plain)})
        self.assertIsNone(spec.rules_root)

    def test_repo_stays_a_thread_namespace(self):
        with self.assertRaises(ProjectSpecError):
            project_spec.spec_from_entry("bad", {"repo": "not-a-repo", "cwd": str(self.dirs["rust"])})


class RulesRootAnchors(Fixture):
    """A relative value must not drift with the process working directory."""

    def test_relative_to_the_project_cwd(self):
        spec = project_spec.spec_from_entry(
            "p", self.entry("rust", rules_root="rules"))
        self.assertEqual(spec.rules_root, (self.dirs["rust"] / "rules").resolve())

    def test_relative_to_the_workbench_root_when_asked(self):
        spec = project_spec.spec_from_entry(
            "p", self.entry("rust", rules_root={"path": "rules/rust", "anchor": "workbench"}),
            workbench_root=self.workbench)
        self.assertEqual(spec.rules_root, (self.workbench / "rules" / "rust").resolve())

    def test_the_workbench_anchor_without_a_root_is_refused(self):
        with self.assertRaises(ProjectSpecError):
            project_spec.spec_from_entry(
                "p", self.entry("rust", rules_root={"path": "r", "anchor": "workbench"}))

    def test_an_unknown_anchor_is_refused(self):
        with self.assertRaises(ProjectSpecError):
            project_spec.spec_from_entry(
                "p", self.entry("rust", rules_root={"path": "r", "anchor": "process-cwd"}))


class SharingRulesIsRefused(Fixture):
    """The defect this batch removes: a second project reading the first's rules."""

    def test_two_projects_in_one_cwd_without_their_own_rules_are_refused(self):
        data = {"projects": {
            "a": {"repo": "o/a", "cwd": str(self.dirs["rust"])},
            "b": {"repo": "o/b", "cwd": str(self.dirs["rust"])},
        }}
        with self.assertRaises(ProjectSpecError) as caught:
            project_spec.specs_from_allowlist(data)
        message = str(caught.exception)
        self.assertIn("a", message)
        self.assertIn("b", message)
        self.assertIn("rules_root", message)

    def test_two_projects_in_one_cwd_with_distinct_rules_are_accepted(self):
        data = {"projects": {
            "a": {"repo": "o/a", "cwd": str(self.dirs["rust"]), "rules_root": "rules-a"},
            "b": {"repo": "o/b", "cwd": str(self.dirs["rust"]), "rules_root": "rules-b"},
        }}
        specs = project_spec.specs_from_allowlist(data)
        self.assertNotEqual(specs["a"].rules_root, specs["b"].rules_root)

    def test_two_projects_in_one_cwd_declaring_the_same_rules_are_refused(self):
        data = {"projects": {
            "a": {"repo": "o/a", "cwd": str(self.dirs["rust"]), "rules_root": "rules"},
            "b": {"repo": "o/b", "cwd": str(self.dirs["rust"]), "rules_root": "rules"},
        }}
        with self.assertRaises(ProjectSpecError):
            project_spec.specs_from_allowlist(data)


class LegacyProjectRoot(Fixture):
    """``charter.project_root`` is one directory; it cannot serve several projects."""

    def test_one_project_still_uses_the_legacy_root(self):
        plain = self.root / "plain"
        plain.mkdir()
        specs = project_spec.specs_from_allowlist(
            {"projects": {"only": {"repo": "o/only", "cwd": str(plain)}}},
            legacy_project_root=str(self.dirs["shared"]))
        self.assertEqual(specs["only"].rules_root, self.dirs["shared"].resolve())

    def test_several_projects_are_refused_with_the_migration_named(self):
        with self.assertRaises(ProjectSpecError) as caught:
            project_spec.specs_from_allowlist(
                self.three(), workbench_root=self.workbench,
                legacy_project_root=str(self.dirs["shared"]))
        message = str(caught.exception)
        self.assertIn("charter.project_root", message)
        self.assertIn("rules_root", message)
        for key in ("rust-project", "python-project", "web-project"):
            self.assertIn(key, message)

    def test_no_legacy_root_changes_nothing(self):
        specs = project_spec.specs_from_allowlist(self.three(), workbench_root=self.workbench)
        self.assertEqual(len(specs), 3)


class TheSpecIsAPublicContract(Fixture):
    """Frozen, serialisable, and the credential is a pointer."""

    def test_the_spec_is_frozen(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust"))
        with self.assertRaises(FrozenInstanceError):
            spec.key = "other"        # type: ignore[misc]

    def test_the_manifest_carries_only_public_fields(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust", model_profile="R"))
        manifest = spec.to_manifest()
        # ``agent_runtime`` joined the public set with P6-3: a migration package
        # that dropped it would restore a Claude project onto Kimi silently.
        # ``mode``/``issues``/``actions``/``roles`` joined with the fleet
        # bring-up: a manifest that dropped them would restore an actor as a
        # watcher with an empty write gate.
        self.assertEqual(sorted(manifest), [
            "actions", "agent_runtime", "at_mode", "credential_ref", "cwd",
            "issues", "key", "mode", "model_profile", "repo", "roles",
            "rules_root", "source_options", "source_provider"])
        json.dumps(manifest)          # a manifest is JSON
        self.assertEqual(manifest["key"], "p")

    def test_the_credential_is_a_pointer_not_key_material(self):
        spec = project_spec.spec_from_entry(
            "p", self.entry("rust", credential="gh-work",
                            credentials={"git": {"ssh_key_path": "/keys/work"}}))
        self.assertEqual(spec.credential_ref, "gh-work")
        self.assertNotIn("PRIVATE", json.dumps(spec.to_manifest()))

    def test_the_git_reference_is_rendered_as_one_pointer_string(self):
        spec = project_spec.spec_from_entry(
            "p", self.entry("rust", credentials={"git": {"ssh_key_path": "/keys/work"}}))
        self.assertEqual(spec.credential_ref, "ssh_key_path=/keys/work")

    def test_no_credential_declared_means_inherit(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust"))
        self.assertEqual(spec.credential_ref, "")
        self.assertEqual(spec.model_profile, "")


class TheAllowlistSchemaCarriesTheNewFields(Fixture):
    """A declared field must survive normalisation, or it is silently dropped."""

    def document(self, entry: dict) -> dict:
        return {"schema_version": 1, "defaults": {}, "projects": {"p": entry}}

    def test_the_new_fields_survive_validation(self):
        out = allowlist_validate.validate(self.document(self.entry(
            "rust", rules_root="rules", model_profile="R", credential="gh",
            source={"provider": "fixture", "options": {"a": 1}})))
        entry = out["projects"]["p"]
        self.assertEqual(entry["rules_root"], "rules")
        self.assertEqual(entry["model_profile"], "R")
        self.assertEqual(entry["credential"], "gh")
        self.assertEqual(entry["source"], {"provider": "fixture", "options": {"a": 1}})

    def test_an_unknown_field_is_refused_by_name(self):
        with self.assertRaises(allowlist_validate.AllowlistError) as caught:
            allowlist_validate.validate(self.document(
                {"repo": "o/p", "cwd": ".", "rule_root": "typo"}))
        self.assertIn("rule_root", str(caught.exception))

    def test_a_validated_entry_becomes_a_spec(self):
        out = allowlist_validate.validate(self.document(
            self.entry("rust", rules_root="rules", model_profile="R")))
        spec = project_spec.spec_from_entry("p", out["projects"]["p"])
        self.assertEqual(spec.model_profile, "R")
        self.assertEqual(spec.rules_root, (self.dirs["rust"] / "rules").resolve())


class TheModeIsDeclaredOrObserve(Fixture):
    """``mode`` is what the project's own process may do; undeclared is observe."""

    def test_an_entry_without_mode_is_observe(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust"))
        self.assertEqual(spec.mode, "observe")

    def test_an_entry_may_declare_assist(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust", mode="assist"))
        self.assertEqual(spec.mode, "assist")

    def test_an_unknown_mode_is_refused_by_name(self):
        with self.assertRaises(project_spec.ProjectSpecError) as caught:
            project_spec.spec_from_entry("p", self.entry("rust", mode="readonly"))
        self.assertIn("mode", str(caught.exception))

    def test_the_manifest_round_trips_the_mode(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust", mode="assist"))
        from super_agent import project_process
        rebuilt = project_process.spec_from_manifest(spec.to_manifest())
        self.assertEqual(rebuilt.mode, "assist")


class ThePolicyListsRideTheSpec(Fixture):
    """issues/actions/roles are the child's write gate; losing them silences it.

    The 2026-12-14 fleet bring-up measured a child whose one-entry allowlist
    carried ``"issues": []``: the write gate refused every issue and the engine
    processed nothing for 36 rounds. The lists must reach the child exactly as
    declared, and stay absent when the deployment declares none.
    """

    def test_declared_lists_are_parsed_and_sorted(self):
        spec = project_spec.spec_from_entry("p", self.entry(
            "rust", mode="assist", issues=[7, 3, 7], actions=["collect", "bind"],
            roles=["pm", "qa", "pm"]))
        self.assertEqual(spec.issues, (3, 7))
        self.assertEqual(spec.actions, ("bind", "collect"))
        self.assertEqual(spec.roles, ("pm", "qa"))

    def test_absent_lists_stay_absent(self):
        spec = project_spec.spec_from_entry("p", self.entry("rust"))
        self.assertEqual((spec.issues, spec.actions, spec.roles), ((), (), ()))

    def test_a_non_integer_issue_is_refused_by_name(self):
        with self.assertRaises(project_spec.ProjectSpecError) as caught:
            project_spec.spec_from_entry("p", self.entry("rust", issues=["x"]))
        self.assertIn("issues", str(caught.exception))

    def test_the_manifest_round_trips_the_lists(self):
        from super_agent import project_process
        spec = project_spec.spec_from_entry("p", self.entry(
            "rust", mode="assist", issues=[3, 7], actions=["collect"],
            roles=["qa"]))
        rebuilt = project_process.spec_from_manifest(spec.to_manifest())
        self.assertEqual(rebuilt.issues, (3, 7))
        self.assertEqual(rebuilt.actions, ("collect",))
        self.assertEqual(rebuilt.roles, ("qa",))


if __name__ == "__main__":
    unittest.main()
