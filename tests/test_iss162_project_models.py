"""L1 tests for #162: a project dimension on the model profile table.

The issue's eight hard criteria, one test class each. Two of them are about the
*shape* of the answer (``source`` must name which layer answered) and the rest
are about behaviour that a config change is supposed to produce:

1. a ``schema_version: 1`` table still loads and produces no WARN -- a deployment
   that upgrades the reader before its file must see no change;
2. ``projects.<p>.profiles.<role>`` beats ``profiles.<role>``;
3. deleting the project override falls back to the global role, ``source=role``;
4. deleting the global role falls back to the built-in default plus a WARN;
5. an undeclared ``--project`` is a refusal, not a silent fall back;
6. ``rotation`` is not project-scoped: ``--project`` never changes the pick
   without ``--profile``;
7. the three levels report ``project`` / ``role`` / ``fallback``;
8. the dispatcher really resolves through this table -- the model it hands to
   ``POST /profile`` is the one the table answered with.

Criterion 8 stops at the request payload on purpose: proving
``usage.record.model`` needs a live session and a billed turn, which this
repository's tests never do. The payload is the last hop a test can observe
offline, and it is the hop the bug would have been in.

Run: ``python -m pytest tests/test_iss162_project_models.py -q``
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

from super_agent import charters
from super_agent import dispatch_cli as D
from super_agent import model_profile_table as table_mod
from super_agent import pick_worker_model as picker
from tests.iss162_support import cmd, dispatch_cwd, isolated_table


def _v2(profiles=None, projects=None) -> dict:
    return {"schema_version": 2,
            "rotation": [{"model": "cb-deepseek-v4.1-flash", "effort": "high"}],
            "profiles": profiles or {},
            "projects": projects or {}}


class SchemaOneStillLoads(unittest.TestCase):
    """判据 1: a v1 table is valid, and reading it prints no WARN."""

    def test_v1_table_loads_and_answers_without_a_warning(self):
        with isolated_table({"schema_version": 1,
                             "rotation": [{"model": "cb-deepseek-v4.1-flash",
                                           "effort": "high"}],
                             "profiles": {"qa": {"model": "qa-model",
                                                 "effort": "medium"}}}):
            rc, out, err = cmd("--profile", "qa", "--json")
            self.assertEqual(rc, 0)
            self.assertEqual(err, "", "a v1 table must not warn")
            got = json.loads(out)
            self.assertEqual(got["source"], "config",
                             "without --project the old pair of sources stays")
            self.assertEqual(got["model"], "qa-model")
            self.assertNotIn("project", got, "no project was named")


class ProjectOverride(unittest.TestCase):
    """判据 2 and 3: the project layer wins, and falling back stays visible."""

    def table(self) -> dict:
        return _v2(profiles={"qa": {"model": "global-qa", "effort": "high"}},
                   projects={"lwa": {"profiles": {"qa": {"model": "lwa-qa",
                                                         "effort": "low"}}}})

    def test_the_project_entry_wins(self):
        with isolated_table(self.table()):
            got = json.loads(cmd("--profile", "qa", "--project", "lwa",
                                 "--json")[1])
        self.assertEqual((got["model"], got["source"]), ("lwa-qa", "project"))
        self.assertEqual(got["project"], "lwa")

    def test_removing_the_project_entry_falls_back_to_the_global_role(self):
        table = self.table()
        table["projects"]["lwa"]["profiles"] = {}
        with isolated_table(table):
            got = json.loads(cmd("--profile", "qa", "--project", "lwa",
                                 "--json")[1])
        self.assertEqual((got["model"], got["source"]), ("global-qa", "role"))

    def test_a_role_the_project_does_not_override_uses_the_global_one(self):
        table = self.table()
        table["profiles"]["pm"] = {"model": "global-pm", "effort": "medium"}
        with isolated_table(table):
            got = json.loads(cmd("--profile", "pm", "--project", "lwa",
                                 "--json")[1])
        self.assertEqual((got["model"], got["source"]), ("global-pm", "role"))


class BuiltInFallback(unittest.TestCase):
    """判据 4: no entry anywhere answers with the default and says so."""

    def test_removing_the_global_role_falls_back_with_a_warning(self):
        table = _v2(profiles={}, projects={"lwa": {"profiles": {}}})
        with isolated_table(table):
            rc, out, err = cmd("--profile", "qa", "--project", "lwa", "--json")
        got = json.loads(out)
        self.assertEqual(rc, 0)
        self.assertEqual(got["model"], picker.FALLBACK_PROFILE["model"])
        self.assertEqual(got["source"], "fallback")
        self.assertIn("[WARN]", err)


class UnknownProjectIsRefused(unittest.TestCase):
    """判据 5: a typo'd project name must not run on the global model."""

    def test_an_undeclared_project_exits_non_zero(self):
        with isolated_table(_v2(profiles={"qa": {"model": "qa-model",
                                                "effort": "high"}})):
            rc, out, err = cmd("--profile", "qa", "--project", "nosuch")
        self.assertNotEqual(rc, 0)
        self.assertIn("nosuch", err)
        self.assertEqual(out, "")

    def test_a_schema_one_table_accepts_any_project(self):
        """#3: no ``projects`` layer is not the same as a typo.

        ``table_problem`` accepts a schema 1 table; an explicit ``--project``
        therefore falls back to the global role profile with a WARN instead of
        ``UnknownProject``.
        """
        with isolated_table({"schema_version": 1,
                             "rotation": [{"model": "cb-deepseek-v4.1-flash",
                                           "effort": "high"}],
                             "profiles": {"qa": {"model": "qa-model",
                                                 "effort": "medium"}}}):
            rc, out, err = cmd("--profile", "qa", "--project", "superagent",
                               "--json")
        self.assertEqual(rc, 0, err)
        got = json.loads(out)
        self.assertEqual((got["model"], got["source"]), ("qa-model", "role"))
        self.assertIn("没有覆盖", err)

    def test_check_project_skips_a_table_without_the_layer(self):
        table_mod.check_project({"schema_version": 1, "profiles": {}}, "any")
        with self.assertRaises(table_mod.UnknownProject):
            table_mod.check_project(_v2(profiles={}, projects={"other": {}}), "any")

    def test_the_table_helper_raises_rather_than_warning(self):
        with self.assertRaises(table_mod.UnknownProject):
            table_mod.pick(_v2(profiles={}), "qa", "nosuch")

    def test_an_inferred_key_degrades_instead_of_failing(self):
        """A directory basename is not a typo: the caller marked it ``lenient``.

        The key is dropped entirely, so the answer is exactly the no-project
        answer -- including its ``source``. Reporting ``role`` there would claim
        a project layer answered when none exists.
        """
        entry, source = table_mod.pick(_v2(profiles={"qa": {"model": "qa-model",
                                                           "effort": "high"}}),
                                       "qa", "some_checkout", lenient=True)
        self.assertEqual((entry["model"], source), ("qa-model", "config"))


class RotationIsNotProjectScoped(unittest.TestCase):
    """判据 6: ``--project`` alone changes nothing; a project ``rotation`` is bad."""

    def test_a_project_alone_does_not_change_the_rotation_pick(self):
        table = _v2(profiles={}, projects={"lwa": {"profiles": {}}})
        table["rotation"] = [{"model": "slot-model", "effort": "low"}]
        with isolated_table(table):
            plain = cmd("--peek", "--json")[1]
            with_project = cmd("--peek", "--project", "lwa", "--json")[1]
        self.assertEqual(json.loads(plain)["model"], "slot-model")
        self.assertEqual(json.loads(plain), json.loads(with_project))

    def test_a_project_rotation_is_a_config_error(self):
        table = _v2(profiles={}, projects={"lwa": {"rotation": [
            {"model": "x", "effort": "high"}], "profiles": {}}})
        with isolated_table(table) as path:
            loaded = picker.load_profiles(str(path))
        self.assertEqual(loaded, {}, "a project rotation makes the table unusable")
        self.assertIn("rotation", table_mod.projects_problem(table["projects"]))


class SourceIsVisible(unittest.TestCase):
    """判据 7: all three levels name themselves in ``--json``."""

    def test_the_three_sources(self):
        full = _v2(profiles={"qa": {"model": "g", "effort": "high"}},
                   projects={"lwa": {"profiles": {"qa": {"model": "p",
                                                         "effort": "low"}}}})
        with isolated_table(full):
            self.assertEqual(json.loads(cmd("--profile", "qa", "--project",
                                            "lwa", "--json")[1])["source"], "project")
        with isolated_table({**full, "projects": {"lwa": {"profiles": {}}}}):
            self.assertEqual(json.loads(cmd("--profile", "qa", "--project",
                                            "lwa", "--json")[1])["source"], "role")
        with isolated_table({**full, "profiles": {},
                             "projects": {"lwa": {"profiles": {}}}}):
            self.assertEqual(json.loads(cmd("--profile", "qa", "--project",
                                            "lwa", "--json")[1])["source"],
                             "fallback")


class DispatchUsesTheTable(unittest.TestCase):
    """判据 8: the dispatcher resolves the model through the table it reads."""

    def _dispatch(self, argv: list[str], table: dict) -> tuple[int, dict, str]:
        """Run a real ``main`` with the network stubbed; return the profile sent."""
        sent: dict = {}

        def fake_apply(_base, _token, _sid, cfg):
            sent.update(cfg)
            return {}

        with isolated_table(table):
            patches = [
                mock.patch.object(D, "quota_gate", lambda: None),
                mock.patch.object(D, "load_catalog",
                                  lambda *a, **k: D.Catalog(
                                      {"codebuddy": ["cb-deepseek-v4.1-flash"]},
                                      {"cb-deepseek-v4.1-flash": {
                                          "provider": "codebuddy",
                                          "support_efforts": ["low", "high"],
                                          "default_effort": "high"}})),
                mock.patch.object(D, "read_token", lambda: "fake-token"),
                mock.patch.object(D, "discover_base", lambda t, p: "http://127.0.0.1:1"),
                mock.patch.object(D, "create_session", lambda *a, **k: "session_fake"),
                mock.patch.object(charters, "charter_layers",
                                  lambda n, cwd="", **kw: ["", "/fake/worker.md", "", ""]),
                mock.patch.object(D, "record_created", lambda *a, **k: None),
                mock.patch.object(D, "apply_profile", fake_apply),
                mock.patch.object(D, "activate_session", lambda *a, **k: None),
                mock.patch.object(D, "model_self_name", lambda *a, **k: "fake-name"),
                mock.patch.object(D, "submit_prompt", lambda *a, **k: None),
                mock.patch.object(D, "guard_token", lambda *a, **k: None),
                mock.patch.object(D, "_sess_events", lambda: mock.Mock(
                    apply_state_dir=lambda *a, **k: None)),
            ]
            [p.start() for p in patches]
            try:
                rc = D.main(argv)
            finally:
                for p in reversed(patches):
                    p.stop()
        return rc, sent, ""

    def test_the_project_model_reaches_the_profile_request(self):
        table = _v2(profiles={"qa": {"model": "cb-deepseek-v4.1-flash",
                                     "effort": "high"}},
                    projects={"lwa": {"profiles": {"qa": {"model":
                                                          "cb-deepseek-v4.1-flash",
                                                          "effort": "low"}}}})
        rc, sent, err = self._dispatch(dispatch_cwd("lwa", ["--profile", "qa"]), table)
        self.assertEqual(rc, 0, err)
        self.assertEqual(sent.get("model"), "cb-deepseek-v4.1-flash")
        self.assertEqual(sent.get("thinking"), "low",
                         "the project's effort must travel, not the global one")

    def test_profile_and_model_together_are_refused(self):
        with self.assertRaises(D.DispatchError):
            D.main(["--task", "x", "--cwd", ".", "--profile", "qa",
                    "--model", "cb-deepseek-v4.1-flash"])


class ProjectWithoutProfileIsRefused(unittest.TestCase):
    """QA cid 7328983185 P0: the guard existed but nothing could reach it.

    ``dispatch_profile.require_project`` was called only from ``enter``, and
    ``enter`` runs only when ``--profile`` is given -- exactly the combination
    the guard exists for skipped it. The dispatch then ran on the global model
    with no word said, which is the silent mis-model #162 exists to remove.

    Both tests below fail on the pre-fix code: the first because no
    ``DispatchError`` is raised, the second because the guard would have to be
    reached from inside the ``--profile`` branch to be reachable at all.
    """

    def test_project_alone_is_refused_before_any_side_effect(self):
        with self.assertRaises(D.DispatchError) as caught:
            D.main(["--task", "x", "--cwd", ".", "--project", "lwa"])
        self.assertIn("--project 只与 --profile 一起用", str(caught.exception))

    def test_the_refusal_happens_before_the_quota_gate(self):
        """A parameter error must not be reported as a quota/config problem."""
        called = []
        with mock.patch.object(D, "quota_gate", lambda: called.append("quota")),                 self.assertRaises(D.DispatchError):
            D.main(["--task", "x", "--cwd", ".", "--project", "lwa"])
        self.assertEqual(called, [], "refused before touching quota or the network")

    def test_project_with_profile_still_works(self):
        """Counter-example: the guard must not block the supported combination."""
        from super_agent import dispatch_profile
        args = type("A", (), {"project": "lwa", "profile": "qa"})()
        dispatch_profile.require_project(args)   # no raise

    def test_the_guard_is_called_from_the_parameter_face_not_the_profile_branch(self):
        """A guard reachable only from the branch it guards is not a guard.

        Pinned as source text because the defect was *placement*: the function
        and its message were correct, and calling it from ``enter`` alone made it
        dead code for the exact flag combination it names. This test fails if a
        later edit moves the call back inside ``elif args.profile:``.
        """
        import inspect

        from super_agent import dispatch_profile
        main_src = inspect.getsource(D.main)
        guard = main_src.index("dispatch_profile.require_project")
        self.assertLess(guard, main_src.index("quota_gate()"),
                        "the refusal must land before any quota/config work")
        self.assertLess(guard, main_src.index("elif args.profile:"),
                        "the guard must run regardless of which model branch is taken")
        self.assertIn("project", inspect.getsource(dispatch_profile.require_project))


if __name__ == "__main__":
    unittest.main()
