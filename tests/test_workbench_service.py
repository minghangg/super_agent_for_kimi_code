"""``workbench_service`` and the root rule behind it (#81 里程碑 1).

The properties pinned here are the ones a "looks configured" bug survives:

* **no root means no answer.** A missing ``$SAFKC_WORKBENCH`` with no evidence
  must refuse, not fall back to this checkout or the working directory. The
  fallback is always plausible, which is exactly why it is silent.
* **an inferred root needs two pieces of evidence** -- a real ``events.jsonl``
  and a workbench marker -- and must say WARN. One piece is how ``brief`` came to
  report a directory it had guessed.
* **inspection does not poison the ambient answer.** ``inspect(<other root>)``
  must leave this process describing its own deployment: the loader caches by
  path, so reading another root into that cache silently moved the deployment.
* **validate is the engine's gate, not a second opinion.** A document the engine
  would refuse must be refused here too, with the engine's own reason.
* **init never overwrites and never nests.** Measured: reusing the checkout's
  config path wrote ``<new root>/new_workbench/config/agent.json``.
* **no credential value is ever reported.** Only the source: env name, file with
  the root stripped, byte count.

Run: ``python -m pytest tests/test_workbench_service.py -q``
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, workbench_root, workbench_service


class _Temp(unittest.TestCase):
    """A scratch directory per test, with the two relevant variables cleared."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._saved = {k: os.environ.get(k) for k in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def workbench(self, name="wb", doc=None) -> Path:
        """A minimal workbench root: ``config/agent.json`` plus the required dirs."""
        root = self.root / name
        (root / "config").mkdir(parents=True)
        for extra in ("data", "handoff"):
            (root / extra).mkdir()
        (root / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1} if doc is None else doc),
            encoding="utf-8")
        return root


class RootResolution(_Temp):
    def test_argument_wins(self):
        root, source = workbench_root.resolve_root(str(self.root), env={})
        self.assertEqual((root, source), (self.root.resolve(), "argument"))

    def test_environment_is_second(self):
        env = {workbench_root.WORKBENCH_ENV: str(self.root)}
        root, source = workbench_root.resolve_root(None, env=env)
        self.assertEqual((root, source), (self.root.resolve(), "env"))

    def test_no_source_refuses_and_names_all_three_ways(self):
        with self.assertRaises(workbench_root.WorkbenchRootMissing) as caught:
            workbench_root.resolve_root(None, env={})
        message = str(caught.exception)
        self.assertIn("SAFKC_WORKBENCH", message)
        self.assertIn("--root", message)
        self.assertIn("init", message)

    def test_the_refusal_is_a_config_error_so_the_cli_exit_code_is_2(self):
        # One handler at the CLI entry turns ConfigError into rc=2; a bespoke
        # exception would have escaped it as a traceback.
        self.assertTrue(issubclass(workbench_root.WorkbenchRootMissing,
                                   agent_config.config_path.__globals__["ConfigError"]))

    def test_inference_needs_a_real_events_file(self):
        wb = self.workbench()
        (wb / "data").mkdir(exist_ok=True)
        # data/ exists as a marker but there is no events.jsonl
        self.assertIsNone(workbench_root.infer_from_runtime(wb / "data"))

    def test_inference_needs_a_marker(self):
        bare = self.root / "bare"
        bare.mkdir()
        (bare / "events.jsonl").write_text("", encoding="utf-8")
        self.assertIsNone(workbench_root.infer_from_runtime(bare))

    def test_inference_finds_the_workbench_above_data(self):
        wb = self.workbench()
        (wb / "data" / "events.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(workbench_root.infer_from_runtime(wb / "data"), wb.resolve())

    def test_inference_finds_a_workbench_that_keeps_runtime_at_its_top(self):
        wb = self.workbench()
        (wb / "events.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(workbench_root.infer_from_runtime(wb), wb.resolve())

    def test_an_inferred_root_is_a_warning_not_an_error(self):
        wb = self.workbench()
        (wb / "data" / "events.jsonl").write_text("", encoding="utf-8")
        out = workbench_service.inspect(env={}, inferred=wb / "data")
        self.assertTrue(out["ok"])
        self.assertEqual(out["evidence"]["root_source"], "inferred")
        self.assertTrue(any(workbench_root.WORKBENCH_ENV in w for w in out["warnings"]))


class Inspect(_Temp):
    def test_a_missing_root_is_a_result_not_an_exception(self):
        out = workbench_service.inspect(env={})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "root_missing")
        self.assertEqual(out["operation"], "inspect")

    def test_reports_the_layout_it_found(self):
        wb = self.workbench()
        out = workbench_service.inspect(str(wb), env={})
        self.assertTrue(out["ok"])
        ev = out["evidence"]
        self.assertEqual(ev["root"], str(wb.resolve()))
        self.assertTrue(ev["config_exists"])
        self.assertEqual(ev["schema_version"], 1)
        self.assertEqual(ev["revision"], workbench_root.revision(wb / "config" / "agent.json"))

    def test_a_missing_required_dir_is_a_warning(self):
        wb = self.workbench()
        (wb / "handoff").rmdir()
        out = workbench_service.inspect(str(wb), env={})
        self.assertTrue(out["ok"])
        self.assertTrue(any("handoff" in w for w in out["warnings"]))

    def test_bad_json_is_reported_with_its_path(self):
        wb = self.workbench()
        (wb / "config" / "agent.json").write_text("{ nope", encoding="utf-8")
        out = workbench_service.inspect(str(wb), env={})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "config_unreadable")
        self.assertIn("agent.json", out["errors"][0])

    def test_an_unsupported_schema_is_refused_not_reinterpreted(self):
        wb = self.workbench(doc={"schema_version": 99})
        out = workbench_service.inspect(str(wb), env={})
        self.assertFalse(out["ok"])
        self.assertIn("99", out["errors"][0])

    def test_inspecting_another_root_does_not_move_the_ambient_deployment(self):
        ambient = self.workbench("ambient", {"schema_version": 1,
                                             "paths": {"state_dir": "data"}})
        os.environ[agent_config.ENV_FILE] = str(ambient / "config" / "agent.json")
        agent_config._reset_cache()
        before = agent_config.describe()["config_path"]
        other = self.workbench("other", {"schema_version": 1,
                                         "paths": {"state_dir": "somewhere"}})
        workbench_service.inspect(str(other), env={})
        self.assertEqual(agent_config.describe()["config_path"], before)

    def test_projects_come_from_the_inspected_root(self):
        wb = self.workbench("one", {"schema_version": 1,
                                    "github": {"projects": {"alpha": "acme/alpha"}}})
        other = self.workbench("two", {"schema_version": 1,
                                       "github": {"projects": {"beta": "acme/beta",
                                                               "gamma": "acme/g"}}})
        self.assertEqual(workbench_service.inspect(str(wb), env={})["evidence"]["projects"], 1)
        self.assertEqual(workbench_service.inspect(str(other), env={})["evidence"]["projects"], 2)

    def test_no_token_value_is_reported(self):
        wb = self.workbench()
        secret = "ghp_" + "x" * 30
        (wb / "auth").mkdir()
        (wb / "auth" / "github.env").write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        out = workbench_service.inspect(str(wb), env={})
        rendered = json.dumps(out, default=str)
        self.assertNotIn(secret, rendered)
        self.assertTrue(out["evidence"]["token"]["configured"])
        self.assertGreater(out["evidence"]["token"]["file_bytes"], 0)

    def test_an_empty_token_file_is_not_configured(self):
        wb = self.workbench()
        (wb / "auth").mkdir()
        (wb / "auth" / "github.env").write_text("", encoding="utf-8")
        out = workbench_service.inspect(str(wb), env={})
        self.assertFalse(out["evidence"]["token"]["configured"])

    def test_redacted_paths_carry_no_absolute_root(self):
        wb = self.workbench()
        out = workbench_service.inspect(str(wb), env={})
        redacted = out["evidence"]["redacted"]
        self.assertEqual(redacted["config_path"], str(Path("config") / "agent.json"))


class Validate(_Temp):
    def test_the_service_accepts_a_document_the_engine_accepts(self):
        out = workbench_service.validate({"schema_version": 1,
                                         "paths": {"state_dir": "data"}})
        self.assertTrue(out["ok"])
        self.assertTrue(out["evidence"]["revision_candidate"])

    def test_the_engine_gate_is_the_one_that_refuses(self):
        # ``engine_preapproved`` is refused by ``config.validate``; the service
        # must surface that reason rather than invent its own rule.
        out = workbench_service.validate(
            {"schema_version": 1, "engine": {"creation_mode": "engine_preapproved"}})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "config_invalid")
        self.assertIn("pm_created", out["errors"][0])

    def test_a_non_mapping_is_a_schema_error(self):
        out = workbench_service.validate(["not", "a", "mapping"])
        self.assertEqual(out["code"], "schema_invalid")

    def test_an_unsupported_schema_version_is_refused(self):
        out = workbench_service.validate({"schema_version": 7})
        self.assertEqual(out["code"], "schema_invalid")

    def test_the_candidate_revision_does_not_depend_on_key_order(self):
        one = workbench_service._candidate_revision({"a": 1, "b": 2})
        two = workbench_service._candidate_revision({"b": 2, "a": 1})
        self.assertEqual(one, two)

    def test_validate_writes_nothing(self):
        wb = self.workbench()
        before = sorted(p.name for p in wb.rglob("*"))
        workbench_service.validate({"schema_version": 1})
        self.assertEqual(sorted(p.name for p in wb.rglob("*")), before)


class Init(_Temp):
    def test_creates_the_layout(self):
        target = self.root / "fresh"
        out = workbench_service.init(str(target), env={})
        self.assertTrue(out["ok"])
        for name in workbench_service.DIRS:
            self.assertTrue((target / name).is_dir(), name)
        self.assertTrue((target / "config" / "agent.json").is_file())

    def test_does_not_nest_a_second_workbench(self):
        target = self.root / "fresh"
        workbench_service.init(str(target), env={})
        self.assertFalse((target / "new_workbench").exists())

    def test_the_generated_engine_floor_holds_the_hold_label(self):
        target = self.root / "fresh"
        workbench_service.init(str(target), env={})
        engine = json.loads((target / "engine.json").read_text(encoding="utf-8"))
        self.assertIn("stage:on-hold", engine["github"]["on_hold_labels"])

    def test_refuses_to_overwrite(self):
        target = self.root / "fresh"
        first = workbench_service.init(str(target), env={})
        self.assertTrue(first["ok"])
        again = workbench_service.init(str(target), env={})
        self.assertFalse(again["ok"])
        self.assertEqual(again["code"], "already_initialized")

    def test_force_rebuilds(self):
        target = self.root / "fresh"
        workbench_service.init(str(target), env={})
        out = workbench_service.init(str(target), env={}, force=True)
        self.assertTrue(out["ok"])

    def test_a_root_is_required(self):
        out = workbench_service.init(None, env={})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "root_required")

    def test_writes_only_inside_the_root(self):
        target = self.root / "fresh"
        workbench_service.init(str(target), env={})
        created = list(target.rglob("*"))
        self.assertTrue(created)
        outside = [p for p in self.root.iterdir() if p != target]
        self.assertEqual(outside, [])

    def test_init_then_inspect_round_trips(self):
        target = self.root / "fresh"
        workbench_service.init(str(target), env={})
        out = workbench_service.inspect(str(target), env={})
        self.assertTrue(out["ok"])
        self.assertTrue(out["evidence"]["config_exists"])
        self.assertEqual(out["evidence"]["schema_version"], 1)
        self.assertEqual(out["warnings"], [])


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
