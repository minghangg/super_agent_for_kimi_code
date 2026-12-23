"""the independent agent document validator and its shared callers.

Covers the registry (default floor, legal private sections), comment keys,
missing/illegal schema_version, the dedicated legacy ``display_tz`` warning,
load/peek/validate/import consistency, and the next-release N-05 strict check.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import (
    agent_config,
    agent_config_validation as validation,
    bootstrap_check,
    config,
    config_defaults,
    workbench_config_service as service,
    workbench_layout,
    workbench_service,
    workbench_ui_legacy,
)


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._saved = os.environ.get(agent_config.ENV_FILE)
        agent_config._reset_cache()

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(agent_config.ENV_FILE, None)
        else:
            os.environ[agent_config.ENV_FILE] = self._saved
        agent_config._reset_cache()
        self._tmp.cleanup()

    def write(self, doc) -> Path:
        path = self.root / "agent.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        os.environ[agent_config.ENV_FILE] = str(path)
        agent_config._reset_cache()
        return path

    def workbench(self) -> Path:
        wb = self.root / "wb"
        (wb / "config").mkdir(parents=True)
        for name in ("data", "handoff", "backups", "auth"):
            (wb / name).mkdir()
        (wb / "allowlist.json").write_text(json.dumps({"schema_version": 1,
                                                       "projects": {}}),
                                          encoding="utf-8")
        return wb


PRIVATE_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data", "trash_root": "trash"},
    "github": {"projects": {"demo": "owner/demo"},
               "project_credentials_dir": "auth/projects"},
    "engine": {"supervisor_keys": ["supervisor"], "supervisor_sid": "sid",
               "session_archive_cmd": "cmd", "at_send": "on"},
    "agent": {"session_root": "sessions"},
    "models": {"profiles_file": "config/model_profiles.json"},
    "quota": {"config_file": "config/dev_quota.json"},
    "autostart": {"tasks": {"wss_bus": "Task"}},
    "charter": {"repo_root": "rules", "supplement_root": "sup",
                "project_prefixes": {"p": "x"}, "map": {"a": "b"}},
    "roles": {"prefixes": {"sup": "SR"}},
    "ctx_gate": {"ledger_file": "data/ledger.jsonl",
                 "thresholds": {"refuse": 0.6, "handoff": 0.8}},
}


class DefaultFloorAndPrivateSections(_Isolated):
    def test_default_agent_floor_passes_load_peek_and_validate(self):
        path = self.write(workbench_layout.AGENT_FLOOR)
        self.assertTrue(agent_config.load(path))
        self.assertTrue(agent_config.peek(path))
        out = workbench_service.validate(workbench_layout.AGENT_FLOOR)
        self.assertTrue(out["ok"], out)
        report = validation.validate(workbench_layout.AGENT_FLOOR, path=path)
        self.assertTrue(report["ok"], report)

    def test_legal_private_sections_pass_load_peek_and_validate(self):
        path = self.write(PRIVATE_DOC)
        self.assertEqual(agent_config.load(path)["agent"]["session_root"],
                         "sessions")
        self.assertTrue(agent_config.peek(path))
        out = workbench_service.validate(PRIVATE_DOC)
        self.assertTrue(out["ok"], out)
        report = validation.audit(PRIVATE_DOC, path=path)
        self.assertTrue(report["ok"], report)
        self.assertIn("ctx_gate", report["private_sections"])
        self.assertIn("models", report["private_sections"])
        self.assertIn("engine.supervisor_keys", report["private_sections"])
        self.assertIn("github.project_credentials_dir",
                      report["private_sections"])
        self.assertEqual(report["unknown_keys"], [])

    def test_comment_keys_are_exempt_at_every_mapping_layer(self):
        doc = {
            "schema_version": 1,
            "_comment": "top",
            "paths": {"_comment_paths": "note", "state_dir": "data"},
            "engine": {"_todo": "x", "supervisor_keys": ["s"]},
            "ctx_gate": {"thresholds": {"_why": "note", "refuse": 0.5}},
        }
        self.assertTrue(validation.validate(doc, path="agent.json")["ok"])
        self.write(doc)
        agent_config._reset_cache()
        self.assertTrue(agent_config.load())


class UnknownAndSchema(unittest.TestCase):
    def test_unknown_top_level_and_nested_keys_name_path_and_dotted_key(self):
        doc = {"schema_version": 1, "paths": {"state_dir": "data",
                                              "bogus_key": 1},
               "unknown_section": {"x": 1}}
        report = validation.validate(doc, path="/tmp/wb/config/agent.json")
        self.assertFalse(report["ok"])
        joined = "\n".join(report["errors"])
        self.assertIn("/tmp/wb/config/agent.json", joined)
        self.assertIn("paths.bogus_key", joined)
        self.assertIn("unknown_section", joined)
        self.assertIn("paths.bogus_key", report["unknown"])

    def test_wrong_field_type_is_refused(self):
        doc = {"schema_version": 1, "engine": {"supervisor_keys": "not-a-list"},
               "paths": {"state_dir": 7}}
        report = validation.validate(doc, path="agent.json")
        self.assertFalse(report["ok"])
        joined = "\n".join(report["errors"])
        self.assertIn("engine.supervisor_keys", joined)
        self.assertIn("paths.state_dir", joined)

    def test_missing_schema_is_accepted_with_a_warning(self):
        report = validation.validate({"paths": {"state_dir": "data"}},
                                     path="agent.json")
        self.assertTrue(report["ok"])
        self.assertTrue(any("schema_version" in line for line in report["warnings"]))

    def test_illegal_or_future_schema_is_refused(self):
        for value in (99, "1", True):
            with self.subTest(value=value):
                report = validation.validate({"schema_version": value},
                                             path="agent.json")
                self.assertFalse(report["ok"])
                self.assertIn("schema_version", report["errors"][0])

    def test_unknown_key_is_refused_by_every_shared_caller(self):
        wb = self._workbench()
        doc = {"schema_version": 1, "paths": {"state_dir": "data"},
               "unknown_section": {"x": 1}}
        path = wb / "config" / "agent.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(agent_config.AgentConfigError) as caught:
            agent_config.peek(path)
        self.assertIn("unknown_section", str(caught.exception))
        out = workbench_service.validate(doc, path=str(path))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "config_invalid")
        self.assertTrue(any("unknown_section" in line for line in out["errors"]))
        self.assertTrue(any("unknown_section" in line for line in out["errors"]))
        made = service.apply(wb, {"schema_version": 1}, "config_import", {
            "files": {"config/agent.json": doc}, "confirm": True})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "invalid_member")
        self.assertIn("unknown_section", "".join(made["errors"]))

    def test_import_accepts_a_default_floor_with_legal_private_sections(self):
        wb = self._workbench()
        doc = {**workbench_layout.AGENT_FLOOR,
               "models": {"profiles_file": "config/model_profiles.json"},
               "ctx_gate": {"thresholds": {"refuse": 0.6}}}
        made = service.apply(wb, {"schema_version": 1}, "config_import", {
            "files": {"config/agent.json": doc}, "confirm": True})
        self.assertTrue(made["ok"], made)
        written = json.loads((wb / "config" / "agent.json").read_text("utf-8"))
        self.assertIn("models", written)

    def test_audit_lists_unknown_private_and_legacy_without_writing(self):
        wb = self._workbench_basic()
        doc = {"paths": {"state_dir": "data"}, "display_tz": "UTC",
               "unknown_section": {"x": 1}}
        path = wb / "config" / "agent.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        before = path.read_bytes()
        row = bootstrap_check.check_agent_config(wb)
        self.assertFalse(row["ok"])
        self.assertIn("unknown_section", row["detail"])
        self.assertIn("display_tz", row["detail"])
        self.assertEqual(path.read_bytes(), before)

    def _workbench(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        wb = Path(tmp.name) / "wb"
        (wb / "config").mkdir(parents=True)
        (wb / "data").mkdir()
        (wb / "allowlist.json").write_text(json.dumps(
            {"schema_version": 1, "projects": {}}), encoding="utf-8")
        return wb

    def _workbench_basic(self):
        return self._workbench()


class AgentDisplayTzLegacy(_Isolated):
    def test_legacy_display_tz_gets_its_own_migration_hint(self):
        path = self.write({"schema_version": 1, "paths": {"state_dir": "data"},
                           "display_tz": "UTC"})
        report = validation.validate(agent_config.load(path), path=path)
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["legacy"]), 1)
        self.assertEqual(report["legacy"][0]["code"], "display_tz_legacy")
        self.assertIn("engine.json", report["legacy"][0]["message"])
        self.assertNotIn("未知配置键", report["legacy"][0]["message"])
        out = workbench_service.validate({"schema_version": 1,
                                          "display_tz": "UTC"})
        self.assertTrue(out["ok"])
        self.assertTrue(any("display_tz" in line for line in out["warnings"]))

    def test_missing_schema_still_loads_for_a_legacy_document(self):
        path = self.write({"paths": {"state_dir": "data"}})
        self.assertEqual(agent_config.load(path)["paths"]["state_dir"], "data")


class NextVersionStrictUiKeys(unittest.TestCase):
    """the next release's strict behaviour is verified in tests only."""

    def test_current_release_accepts_legacy_ui_engine_keys(self):
        self.assertFalse(workbench_ui_legacy.STRICT_LEGACY_UI)
        cfg = config.load(overrides={
            "workbench_ui": {"session_days": 99, "max_failures": 9,
                             "lockout_minutes": 90}})
        self.assertEqual(cfg["workbench_ui"]["session_days"], 99)

    def test_strict_release_refuses_residual_keys_with_migration_error(self):
        saved_flag = workbench_ui_legacy.STRICT_LEGACY_UI
        saved_allowed = config_defaults.ALLOWED_KEYS["workbench_ui"]
        try:
            workbench_ui_legacy.STRICT_LEGACY_UI = True
            config_defaults.ALLOWED_KEYS["workbench_ui"] = frozenset(
                {"enabled", "host", "port"})
            with self.assertRaises(config.ConfigError) as caught:
                config.validate(dict(config.DEFAULTS, workbench_ui={
                    "session_days": 99}))
        finally:
            workbench_ui_legacy.STRICT_LEGACY_UI = saved_flag
            config_defaults.ALLOWED_KEYS["workbench_ui"] = saved_allowed
        message = str(caught.exception)
        self.assertIn("legacy_ui_keys", message)
        self.assertIn("workbench_ui_legacy", message)
        self.assertIn("session_days", message)

    def test_removing_the_allowed_keys_alone_also_refuses_dedicated_error(self):
        saved_allowed = config_defaults.ALLOWED_KEYS["workbench_ui"]
        try:
            config_defaults.ALLOWED_KEYS["workbench_ui"] = frozenset(
                {"enabled", "host", "port"})
            with self.assertRaises(config.ConfigError) as caught:
                config.validate(dict(config.DEFAULTS,
                                     workbench_ui={"lockout_minutes": 90}))
        finally:
            config_defaults.ALLOWED_KEYS["workbench_ui"] = saved_allowed
        self.assertIn("legacy_ui_keys", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
