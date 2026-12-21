"""P5 S2: the one child config a project process runs with.

The fleet gives each project its own process. That only stays true if the config
handed to it names **one** repo, **one** runtime root and **one** credential, and
if nothing in it can answer for another project. This file pins each half:

1. identity comes from the spec: ``github.repo``, ``workspace_root`` and the
   allowlist entry are the spec's, and a ``base`` config naming another repo or
   another runtime root cannot survive;
2. session files are the runtime root's: ``state_dir`` ==
   ``engine.session_state_dir`` == ``runtime_root``, so ``sessions.json``,
   ``issue_sessions.json`` and ``ledger.jsonl`` resolve there;
3. the credential is a pointer: ``credential_ref`` travels by name, a deployment
   token pointer is dropped, and :func:`project_token` raises rather than
   falling back to the global token;
4. the emitted config is one the S1 headless path accepts (no listening
   section), and the allowlist document resolves with ``specs_from_allowlist``;
5. ``--print-config`` prints the redacted config, writes nothing, and creates no
   directory.

Run: ``python -m pytest tests/test_p5_s2_project_config.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from super_agent import config as config_mod
from super_agent import project_process as pp
from super_agent.project_spec import ProjectSpec

# Paths in this file must stay absolute on *both* platforms: the engine under
# test refuses relative or drive-only paths (a child config must not drift with
# the spawner's cwd), and ``D:/...`` is relative on Linux.
_CWD_ALPHA = Path(tempfile.gettempdir()) / "safkc_p5_alpha"
_CWD_BETA = Path(tempfile.gettempdir()) / "safkc_p5_beta"


def _spec(**overrides) -> ProjectSpec:
    base = {"key": "alpha", "repo": "owner/alpha", "cwd": _CWD_ALPHA,
            "rules_root": None, "source_provider": "github",
            "source_options": {"source": "fixture", "fixture": "D:/fx.json"},
            "credential_ref": "alpha-acct", "model_profile": "R",
            "at_mode": False}
    base.update(overrides)
    return ProjectSpec(**base)


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="p5s2_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = self.root / "projects" / "alpha" / "runtime"


class TestIdentityComesFromTheSpec(_Tmp):
    def test_repo_cwd_and_runtime_come_from_the_arguments(self):
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(cfg["github"]["repo"], "owner/alpha")
        self.assertEqual(Path(cfg["workspace_root"]), _CWD_ALPHA)
        self.assertEqual(Path(cfg["state_dir"]), self.runtime)

    def test_a_base_cannot_name_another_repo_or_root(self):
        """The overwrite is unconditional: a base is carried, not trusted."""
        other = config_mod.load(None, {
            "github": {"source": "live", "repo": "evil/other"},
            "state_dir": str(self.root / "other"),
            "engine": {"session_state_dir": str(self.root / "other")}})
        cfg = pp.build_child_config(_spec(), self.runtime, base=other)
        self.assertEqual(cfg["github"]["repo"], "owner/alpha")
        self.assertEqual(Path(cfg["state_dir"]), self.runtime)
        self.assertEqual(Path(cfg["engine"]["session_state_dir"]), self.runtime)

    def test_a_relative_runtime_root_or_cwd_is_refused(self):
        with self.assertRaises(pp.ProjectConfigError):
            pp.build_child_config(_spec(), "projects/alpha/runtime")
        with self.assertRaises(pp.ProjectConfigError):
            pp.build_child_config(_spec(cwd=Path("relative/dir")), self.runtime)

    def test_an_unimplemented_provider_is_refused(self):
        with self.assertRaises(pp.ProjectConfigError):
            pp.build_child_config(_spec(source_provider="gitlab"), self.runtime)

    def test_source_options_reach_the_github_section(self):
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(cfg["github"]["source"], "fixture")
        self.assertEqual(cfg["github"]["fixture"], "D:/fx.json")
        self.assertEqual(cfg["sources"]["github"]["options"]["credential_ref"],
                         "alpha-acct")


class TestSessionFilesBelongToTheRuntimeRoot(_Tmp):
    def test_both_roots_point_at_the_runtime_root(self):
        cfg = pp.build_child_config(_spec(), self.runtime)
        from super_agent import session_events

        self.assertEqual(Path(cfg["state_dir"]), self.runtime)
        self.assertEqual(Path(cfg["paths"]["state_dir"]), self.runtime)
        self.assertEqual(Path(cfg["engine"]["session_state_dir"]), self.runtime)
        self.assertEqual(session_events.resolve_session_root(cfg), self.runtime)
        self.assertEqual(session_events.resolve_sessions_path(cfg),
                         self.runtime / "sessions.json")
        self.assertEqual(Path(cfg["engine"]["project_allowlist"]),
                         self.runtime / pp.ALLOWLIST_NAME)

    def test_the_session_root_differs_from_the_project_cwd(self):
        """cwd is where sessions run; the root is where their state lives."""
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertNotEqual(Path(cfg["engine"]["session_state_dir"]),
                            Path(cfg["workspace_root"]))

    def test_a_declared_shared_session_stream_survives_into_the_child(self):
        """Deployment-wide binding stream wins over the runtime-local default.

        PM binds from the deployment config, so a child must read that same
        stream; setting session_state_dir to the runtime root would shadow it
        (resolver ranks session_state_dir above session_events_path) and the
        child's live_bindings would rebuild from an empty file (#47).
        """
        base = config_mod.load(None, {
            "engine": {"session_events_path": "D:/wb/data/events.jsonl"}})
        cfg = pp.build_child_config(_spec(), self.runtime, base=base)
        self.assertEqual(cfg["engine"]["session_events_path"],
                         "D:/wb/data/events.jsonl")
        self.assertFalse(cfg["engine"].get("session_state_dir"),
                         "runtime-local root must not shadow the shared stream")
        # And without a declared stream, the runtime-local default applies.
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(Path(cfg["engine"]["session_state_dir"]), self.runtime)


class TestTheAllowlistHasOneEntry(_Tmp):
    def test_one_project_with_its_own_fields(self):
        spec = _spec(rules_root=_CWD_ALPHA / ".kimi/rules", at_mode=True)
        document = pp.allowlist_document(spec, mode="assist")
        self.assertEqual(list(document["projects"]), ["alpha"])
        entry = document["projects"]["alpha"]
        self.assertEqual(entry["repo"], "owner/alpha")
        self.assertEqual(Path(entry["rules_root"]), _CWD_ALPHA / ".kimi/rules")
        self.assertEqual(entry["credential"], "alpha-acct")
        self.assertEqual(entry["model_profile"], "R")
        self.assertTrue(entry["at_mode"])
        self.assertEqual(entry["mode"], "assist")

    def test_the_document_round_trips_through_the_spec_reader(self):
        from super_agent import project_spec

        spec = _spec(rules_root=_CWD_ALPHA / ".kimi/rules")
        document = pp.allowlist_document(spec)
        specs = project_spec.specs_from_allowlist(document)
        self.assertEqual(list(specs), ["alpha"])
        back = specs["alpha"]
        self.assertEqual((back.repo, back.credential_ref, back.model_profile),
                         ("owner/alpha", "alpha-acct", "R"))

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaises(pp.ProjectConfigError):
            pp.allowlist_document(_spec(), mode="readonly")


class TestTheCredentialIsAPointer(_Tmp):
    def test_no_deployment_token_pointer_survives(self):
        base = config_mod.load(None, {"github": {"source": "none"}})
        base["github"]["token_file"] = "D:/auth/github.env"
        base["github"]["token_env"] = "GITHUB_TOKEN"
        cfg = pp.build_child_config(_spec(), self.runtime, base=base)
        self.assertNotIn("token_file", cfg["github"])
        self.assertNotIn("token_env", cfg["github"])
        self.assertEqual(cfg[pp.PROCESS_META_KEY]["credential_ref"], "alpha-acct")

    def test_key_material_in_the_ref_is_refused(self):
        with self.assertRaises(pp.ProjectConfigError):
            pp.build_child_config(_spec(credential_ref="-----BEGIN " + "PRIVATE KEY-----"),
                                  self.runtime)

    def test_a_named_ref_resolves_under_the_given_directory(self):
        path, problem = pp.credential_path(_spec(), project_dir=self.root / "auth")
        self.assertEqual(problem, "")
        self.assertEqual(path, self.root / "auth" / "alpha-acct.env")

    def test_an_empty_ref_names_the_project_file(self):
        path, _problem = pp.credential_path(_spec(credential_ref=""),
                                            project_dir=self.root / "auth")
        self.assertEqual(path, self.root / "auth" / "alpha.env")

    def test_a_git_helper_reference_is_not_a_token_file(self):
        path, problem = pp.credential_path(_spec(credential_ref="helper=store"))
        self.assertIsNone(path)
        self.assertIn("git", problem)

    def test_project_token_reads_the_project_file(self):
        auth = self.root / "auth"
        auth.mkdir()
        (auth / "alpha-acct.env").write_text("GITHUB_TOKEN=alpha-token\n",
                                             encoding="utf-8")
        self.assertEqual(pp.project_token(_spec(), project_dir=auth),
                         "alpha-token")

    def test_project_token_refuses_instead_of_using_the_global_token(self):
        """The counter-example: the global token exists, and must not be used."""
        import os
        from unittest import mock

        auth = self.root / "auth"
        auth.mkdir()
        with (mock.patch.dict(os.environ,
                              {"GITHUB_TOKEN": "global-should-not-appear"}),
              self.assertRaises(pp.ProjectConfigError) as caught):
            pp.project_token(_spec(), project_dir=auth)
        self.assertIn("拒绝回落全局 token", str(caught.exception))
        self.assertNotIn("global-should-not-appear", str(caught.exception))


class TestTheEmittedConfigIsHeadlessShaped(_Tmp):
    def test_no_listening_section_and_at_is_off(self):
        base = config_mod.load(None, {
            "readapi": {"port": 59001},
            "workbench_ui": {"port": 59002},
            "engine": {"at_question_port": 59003}})
        cfg = pp.build_child_config(_spec(), self.runtime, base=base)
        self.assertNotIn("readapi", cfg)
        self.assertNotIn("workbench_ui", cfg)
        self.assertEqual(cfg["engine"]["at_service"], "off")

    def test_the_s1_refusal_list_is_empty_for_this_config(self):
        from super_agent import launcher_cli

        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(launcher_cli.headless_refusals(cfg), [])

    def test_the_bus_port_stays_the_client_address(self):
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(cfg["bus"]["port"], 58800)


class TestManifestRoundTrip(unittest.TestCase):
    def test_to_manifest_then_spec_from_manifest(self):
        original = _spec(rules_root=_CWD_ALPHA / ".kimi/rules", at_mode=True)
        rebuilt = pp.spec_from_manifest(original.to_manifest())
        self.assertEqual(rebuilt.key, original.key)
        self.assertEqual(rebuilt.repo, original.repo)
        self.assertEqual(rebuilt.cwd, original.cwd)
        self.assertEqual(rebuilt.rules_root, original.rules_root)
        self.assertEqual(rebuilt.credential_ref, original.credential_ref)
        self.assertTrue(rebuilt.at_mode)

    def test_a_bad_repo_is_refused(self):
        with self.assertRaises(pp.ProjectConfigError):
            pp.spec_from_manifest({"key": "a", "repo": "no-slash",
                                   "cwd": "D:/x"})

    def test_an_unknown_field_is_named(self):
        with self.assertRaises(pp.ProjectConfigError) as caught:
            pp.spec_from_manifest({"key": "a", "repo": "o/r", "cwd": "D:/x",
                                   "surprise": 1})
        self.assertIn("surprise", str(caught.exception))


class TestPrintConfigWritesNothing(_Tmp):
    def run_cli(self, argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pp.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_it_prints_the_redacted_config_and_creates_nothing(self):
        spec_path = self.root / "spec.json"
        spec_path.write_text(json.dumps(_spec().to_manifest()), encoding="utf-8")
        rc, out, _err = self.run_cli(["--spec", str(spec_path),
                                      "--runtime-root", str(self.runtime),
                                      "--print-config"])
        self.assertEqual(rc, 0)
        printed = json.loads(out)
        self.assertEqual(printed["github"]["repo"], "owner/alpha")
        self.assertNotIn("token_file", printed["github"])
        self.assertEqual(printed[pp.PROCESS_META_KEY]["key"], "alpha")
        self.assertIn("allowlist", printed[pp.PROCESS_META_KEY])
        self.assertFalse(self.runtime.exists(), "打印配置不得建目录")

    def test_allowlist_plus_key_selects_one_project(self):
        """Two projects in one file; ``--key`` decides which config is printed.

        They must not share a cwd (the spec reader refuses that by design), so
        the second project gets its own directory and rules root.
        """
        document = pp.allowlist_document(_spec())
        beta = _spec(key="beta", repo="owner/beta", cwd=_CWD_BETA,
                     rules_root=_CWD_BETA / ".kimi/rules",
                     credential_ref="beta-acct")
        document["projects"]["beta"] = pp.allowlist_document(
            beta)["projects"]["beta"]
        path = self.root / "allowlist.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        rc, out, _err = self.run_cli(["--allowlist", str(path), "--key", "beta",
                                      "--runtime-root", str(self.runtime),
                                      "--print-config"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["github"]["repo"], "owner/beta")

    def test_a_missing_key_exits_two(self):
        document = pp.allowlist_document(_spec())
        path = self.root / "allowlist.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        rc, _out, err = self.run_cli(["--allowlist", str(path), "--key", "nope",
                                      "--runtime-root", str(self.runtime),
                                      "--print-config"])
        self.assertEqual(rc, 2)
        self.assertIn("nope", err)

    def test_without_print_config_it_refuses(self):
        with self.assertRaises(SystemExit):
            pp.main(["--runtime-root", str(self.runtime), "--spec", "x.json"])


class TestTheModeComesFromTheSpec(_Tmp):
    """``mode`` decides what the child process may do; undeclared is observe.

    The fleet spec table declares ``assist`` for a worked project; without the
    propagation the child config fell back to the public default (observe) and
    the project silently collected nothing (2026-12-14, measured on both
    children). The spec is the only source: a carried-over base cannot talk a
    child into acting, and a spec that declares nothing stays a watcher.
    """

    def test_a_spec_without_mode_is_observe(self):
        cfg = pp.build_child_config(_spec(), self.runtime)
        self.assertEqual(cfg["mode"], "observe")

    def test_a_spec_declaring_assist_runs_assist(self):
        cfg = pp.build_child_config(_spec(mode="assist"), self.runtime)
        self.assertEqual(cfg["mode"], "assist")

    def test_the_spec_mode_beats_the_base_mode(self):
        base = config_mod.load(None, {"mode": "assist"})
        cfg = pp.build_child_config(_spec(), self.runtime, base=base)
        self.assertEqual(cfg["mode"], "observe")

    def test_an_invalid_spec_mode_falls_back_never_propagates(self):
        cfg = pp.build_child_config(_spec(mode="readonly"), self.runtime)
        self.assertEqual(cfg["mode"], "observe")

    def test_the_allowlist_document_mode_follows_the_child_config(self):
        """The controller passes the config mode through; assert the pair here."""
        spec = _spec(mode="assist")
        cfg = pp.build_child_config(spec, self.runtime)
        entry = pp.allowlist_document(spec, mode=str(cfg.get("mode") or "observe"))
        self.assertEqual(entry["projects"]["alpha"]["mode"], "assist")

    def test_the_policy_lists_reach_the_document(self):
        """The child's one-entry allowlist is its write gate; nothing may drop."""
        spec = _spec(mode="assist", issues=(7, 3), actions=("bind", "collect"),
                     roles=("pm", "qa"))
        entry = pp.allowlist_document(spec)["projects"]["alpha"]
        self.assertEqual(entry["issues"], [3, 7])
        self.assertEqual(entry["actions"], ["bind", "collect"])
        self.assertEqual(entry["roles"], ["pm", "qa"])

    def test_undeclared_lists_stay_out_of_the_document(self):
        entry = pp.allowlist_document(_spec())["projects"]["alpha"]
        # The schema backfills all three with its own defaults; what the
        # document must not do is invent them from the spec's empty tuples.
        self.assertEqual(entry["issues"], [])
        self.assertEqual(entry["actions"], ["collect", "reconcile"])
        self.assertEqual(entry["roles"], ["worker", "qa"])


if __name__ == "__main__":
    unittest.main()
