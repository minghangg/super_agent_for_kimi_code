"""Config-package member validation, whitelist, merge and zero-write refusals."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import (
    workbench_config_members as members_mod,
    workbench_config_package as pkg_mod,
    workbench_config_service as service,
    workbench_config_write as writer,
    workbench_layout,
    workbench_service,
)
from super_agent import workbench_config_io as cfg_io

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "issues": [1, 2],
                 "actions": ["collect", "reconcile"], "roles": ["worker", "qa"]},
    },
}
UI_DOC = {"schema_version": 1, "workbench_ui": {
    "password_hash": "pbkdf2_sha256$synthetic", "session_days": 12,
    "max_failures": 4, "lockout_minutes": 25, "leftover_days": 9}}


def _json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _rehash_package(package: dict, kind: str, new_doc: dict) -> dict:
    out = copy.deepcopy(package)
    for member in out["members"]:
        if member["kind"] == kind:
            out["files"][member["payload_key"]] = new_doc
            raw = pkg_mod.canonical_bytes(new_doc)
            member["sha256"] = hashlib.sha256(raw).hexdigest()
            member["bytes"] = len(raw)
            return out
    raise AssertionError(f"no member {kind}")


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = self.base / "src"
        self.dst = self.base / "dst"
        workbench_service.init(str(self.src))
        workbench_service.init(str(self.dst))
        _json(self.src / "allowlist.json", ALLOWLIST)
        _json(self.src / "config" / "workbench_ui.json", UI_DOC)
        self.agent = json.loads(
            (self.src / "config" / "agent.json").read_text("utf-8"))

    def tearDown(self):
        self._tmp.cleanup()

    def export(self, **kwargs) -> dict:
        out = service.export(str(self.src), self.agent, "config_export",
                             kwargs)
        self.assertTrue(out["ok"], out)
        return json.loads(out["text"])

    def preview(self, package: dict, *, dst=None):
        dst = dst or self.dst
        doc = json.loads((dst / "config" / "agent.json").read_text("utf-8"))
        return service.preview(str(dst), doc, "config_import", package)

    def apply(self, package: dict, *, dst=None, **options):
        dst = dst or self.dst
        doc = json.loads((dst / "config" / "agent.json").read_text("utf-8"))
        return service.apply(str(dst), doc, "config_import",
                             {**package, **options, "confirm": True})


class MemberValidators(unittest.TestCase):
    def test_valid_member_documents_pass(self):
        good = {
            "agent": workbench_layout.AGENT_FLOOR,
            "engine": {"role": "supervisor", "mode": "observe",
                       "state_dir": "data"},
            "allowlist": ALLOWLIST,
            "gh_projects": {"projects": {"demo": "owner/demo"}},
            "model_profiles": {"schema_version": 1,
                               "rotation": [{"model": "m", "effort": "high"}],
                               "profiles": {"qa": {"model": "m",
                                                   "effort": "high"}}},
            "roles": {"roles": {"worker": {"aliases": ["wk"],
                                           "prefix": "WK"}}},
            "workbench_ui": {"schema_version": 1,
                             "workbench_ui": {"session_days": 30,
                                              "leftover_days": 7}},
        }
        for kind, doc in good.items():
            with self.subTest(kind=kind):
                result = members_mod.validate_config_member(kind, doc)
                self.assertTrue(result["ok"], result)

    def test_invalid_members_are_refused(self):
        cases = [
            ("agent", {"schema_version": 1, "unknown": 1}),
            ("engine", {"mode": "bogus"}),
            ("allowlist", {"schema_version": 99, "projects": {}}),
            ("gh_projects", {"projects": {"demo": "not-a-repo"}}),
            ("model_profiles", {"schema_version": 9}),
            ("roles", {"roles": {"bogus": {}}}),
            ("workbench_ui", {"schema_version": 1,
                              "workbench_ui": {"unknown_key": 1}}),
            ("workbench_ui", {"schema_version": 1,
                              "workbench_ui": {"leftover_days": 0}}),
        ]
        for kind, doc in cases:
            with self.subTest(kind=kind, doc=doc):
                result = members_mod.validate_config_member(kind, doc)
                self.assertFalse(result["ok"], result)

    def test_overlay_whitelist_and_new_projects(self):
        overlay = {"projects": {"demo": {"cwd": "/tmp/x"}}}
        result = members_mod.validate_config_member(
            "allowlist_overlay", overlay, tracked=ALLOWLIST)
        self.assertFalse(result["ok"])
        self.assertIn("越权字段", result["errors"][0])
        new_proj = {"projects": {"new": {"repo": "o/n"}}}
        result = members_mod.validate_config_member(
            "allowlist_overlay", new_proj, tracked=ALLOWLIST)
        self.assertFalse(result["ok"])
        self.assertIn("不能引入新项目", result["errors"][0])
        ok = {"projects": {"demo": {"repo": "owner/real", "issues": [5]}}}
        self.assertTrue(members_mod.validate_config_member(
            "allowlist_overlay", ok, tracked=ALLOWLIST)["ok"])

    def test_ui_hash_shape_and_unknown_keys(self):
        self.assertTrue(members_mod.validate_config_member(
            "workbench_ui", {"schema_version": 1,
                             "workbench_ui": {"password_hash": "pbkdf2$fake"}}
            )["ok"])
        bad = members_mod.validate_config_member(
            "workbench_ui", {"schema_version": 1,
                             "workbench_ui": {"password_hash": 123}})
        self.assertFalse(bad["ok"])
        bad_top = members_mod.validate_config_member(
            "workbench_ui", {"schema_version": 1, "other": {}})
        self.assertFalse(bad_top["ok"])

    def test_credential_pointer_rejects_key_material(self):
        doc = copy.deepcopy(ALLOWLIST)
        doc["projects"]["demo"]["credential"] = "gh" + "p_" + "a" * 30
        self.assertFalse(members_mod.validate_config_member(
            "allowlist", doc)["ok"])
        doc["projects"]["demo"]["credential"] = "auth/projects/demo.env"
        self.assertTrue(members_mod.validate_config_member(
            "allowlist", doc)["ok"])

    def test_gh_projects_cross_source_problems_and_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gh_path = _json(root / "config" / "gh_projects.json",
                            {"projects": {"demo": "owner/other"}})
            agent = {"github": {"projects_file": "config/gh_projects.json"}}
            bad = members_mod.validate_config_member(
                "gh_projects", {"projects": {"demo": "owner/demo"}},
                root=root, doc=agent, allowlist=ALLOWLIST)
            self.assertFalse(bad)
            self.assertFalse(bad["ok"])
            self.assertTrue(any("demo" in line for line in bad["errors"]))
            _json(gh_path, {"projects": {"demo": "owner/demo"}})
            good = members_mod.validate_config_member(
                "gh_projects", {"projects": {"demo": "owner/demo"}},
                root=root, doc=agent, allowlist=ALLOWLIST)
            self.assertTrue(good)
            self.assertTrue(good["ok"])

class ExportRules(_Base):
    def test_masked_hash_and_ui_fields_survive(self):
        package = self.export()
        ui = package["files"]["config/workbench_ui.json"]["workbench_ui"]
        self.assertNotIn("password_hash", ui)
        self.assertEqual(ui["leftover_days"], 9)
        self.assertEqual(ui["session_days"], 12)


class WhitelistAndZeroWrite(_Base):
    def test_runtime_unknown_duplicate_and_bad_members_are_refused(self):
        package = self.export()
        before = _tree(self.dst)
        bad_runtime = copy.deepcopy(package)
        bad_runtime["files"]["data/sessions.json"] = {"x": 1}
        bad_runtime["members"].append({
            "kind": "agent", "source_binding": "root://data/sessions.json",
            "target_binding": "root://data/sessions.json", "sensitive": False,
            "sha256": hashlib.sha256(pkg_mod.canonical_bytes({"x": 1})).hexdigest(),
            "bytes": len(pkg_mod.canonical_bytes({"x": 1})),
            "payload_key": "data/sessions.json"})
        result = self.preview(bad_runtime)
        self.assertFalse(result["ok"])
        self.assertIn(result["code"], ("forbidden_member", "unknown_member"))
        self.assertEqual(_tree(self.dst), before)
        duplicated = copy.deepcopy(package)
        duplicated["members"].append(copy.deepcopy(duplicated["members"][0]))
        result = self.preview(duplicated)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "forbidden_member")
        invalid = _rehash_package(package, "allowlist",
                                  {"schema_version": 99, "projects": {}})
        result = self.apply(invalid, dst=self.dst)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "invalid_member")
        self.assertEqual(_tree(self.dst), before)

    def test_v3_escaping_binding_is_forbidden_and_writes_nothing(self):
        package = self.export()
        package["members"][0]["target_binding"] = "root://../escape.json"
        before = _tree(self.dst)
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "forbidden_member")
        self.assertEqual(_tree(self.dst), before)

    def test_v3_missing_top_level_fields_are_refused(self):
        package = self.export()
        before = _tree(self.dst)
        for field in ("created_at", "code_commit", "format_revision",
                      "deletions", "include_sensitive"):
            with self.subTest(field=field):
                bad = copy.deepcopy(package)
                bad.pop(field)
                out = self.preview(bad)
                self.assertFalse(out["ok"])
                self.assertEqual(out["code"], "invalid_package")
        self.assertEqual(_tree(self.dst), before)

    def test_v2_runtime_and_unknown_members_are_refused(self):
        doc = {"schema_version": 2, "files": {
            "config/agent.json": self.agent,
            "data/sessions.json": {"x": 1},
            "config/random.json": {"x": 1}}}
        out = self.preview(doc)
        self.assertFalse(out["ok"])
        self.assertIn("forbidden_member", out["errors"][0] + out["code"])
        doc2 = {"schema_version": 2, "files": {
            "config/agent.json": self.agent, "config/random.json": {"x": 1}}}
        out2 = self.preview(doc2)
        self.assertFalse(out2["ok"])
        self.assertEqual(out2["code"], "unknown_member")
        self.assertIn("config/random.json", out2["errors"][0])

    def test_runtime_member_apply_leaves_all_targets_unchanged(self):
        package = self.export()
        before = _tree(self.dst)
        package["files"]["state/index.json"] = {"x": 1}
        raw = pkg_mod.canonical_bytes({"x": 1})
        package["members"].append({
            "kind": "agent", "source_binding": "root://state/index.json",
            "target_binding": "root://state/index.json", "sensitive": False,
            "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "payload_key": "state/index.json"})
        out = self.apply(package)
        self.assertFalse(out["ok"])
        self.assertEqual(_tree(self.dst), before)


class MergeSemantics(_Base):
    def test_target_extra_project_preserved_lists_replace_and_diff_visible(self):
        target_allow = copy.deepcopy(ALLOWLIST)
        target_allow["projects"]["keep-me"] = {
            "repo": "owner/keep", "cwd": ".", "issues": [],
            "actions": ["collect"], "roles": ["worker"]}
        target_allow["projects"]["demo"]["issues"] = [9]
        target_allow["projects"]["demo"]["actions"] = ["collect"]
        _json(self.dst / "allowlist.json", target_allow)
        package = self.export()
        pre = self.preview(package)
        self.assertTrue(pre["ok"], pre)
        allow_ev = next(m for m in pre["evidence"]["members"]
                        if m["kind"] == "allowlist")
        paths = {row["path"]: row for row in allow_ev["rows"]}
        self.assertIn("projects.demo.issues", paths)
        self.assertEqual(paths["projects.demo.issues"]["before"], [9])
        self.assertEqual(paths["projects.demo.issues"]["after"], [1, 2])
        self.assertTrue(any(row["path"] == "projects.demo.actions"
                            for row in pre["evidence"]["effective_diff"]))
        out = self.apply(package)
        self.assertTrue(out["ok"], out)
        written = json.loads((self.dst / "allowlist.json").read_text("utf-8"))
        self.assertIn("keep-me", written["projects"])
        self.assertEqual(written["projects"]["demo"]["issues"], [1, 2])
        self.assertEqual(written["projects"]["demo"]["actions"],
                         ["collect", "reconcile"])

    def test_explicit_deletions_remove_only_listed_keys(self):
        package = self.export()
        package["deletions"] = ["projects.demo"]
        pre = self.preview(package)
        self.assertTrue(pre["ok"], pre)
        allow_ev = next(m for m in pre["evidence"]["members"]
                        if m["kind"] == "allowlist")
        self.assertTrue(any(row["kind"] == "removed"
                            for row in allow_ev["rows"]))
        out = self.apply(package)
        self.assertTrue(out["ok"], out)
        written = json.loads((self.dst / "allowlist.json").read_text("utf-8"))
        self.assertNotIn("demo", written["projects"])

    def test_gh_projects_repo_conflict_blocks_apply(self):
        _json(self.src / "config" / "gh_projects.json",
              {"projects": {"demo": "owner/demo"}})
        package = self.export()
        package["files"]["config/gh_projects.json"] = {
            "projects": {"demo": "evil/elsewhere"}}
        member = next(m for m in package["members"]
                      if m["kind"] == "gh_projects")
        raw = pkg_mod.canonical_bytes(package["files"]["config/gh_projects.json"])
        member["sha256"] = hashlib.sha256(raw).hexdigest()
        member["bytes"] = len(raw)
        before = _tree(self.dst)
        out = self.apply(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "sources_disagree")
        self.assertEqual(_tree(self.dst), before)

    def test_credential_pointer_change_needs_confirmation(self):
        target_allow = copy.deepcopy(ALLOWLIST)
        target_allow["projects"]["demo"]["credential"] = "auth/projects/old.env"
        _json(self.dst / "allowlist.json", target_allow)
        package = self.export()
        package["files"]["allowlist.json"]["projects"]["demo"]["credential"] = \
            "auth/projects/demo.env"
        member = next(m for m in package["members"]
                      if m["kind"] == "allowlist")
        raw = pkg_mod.canonical_bytes(package["files"]["allowlist.json"])
        member["sha256"] = hashlib.sha256(raw).hexdigest()
        member["bytes"] = len(raw)
        pre = self.preview(package)
        self.assertTrue(pre["ok"], pre)
        self.assertTrue(any("凭据指针" in line for line in pre["warnings"]))
        refused = self.apply(package)
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["code"], "confirm_credential_change_required")
        out = self.apply(package, confirm_credential_change=True)
        self.assertTrue(out["ok"], out)

    def test_multiwrite_failure_rolls_back_all_documents(self):
        (self.src / "config" / "model_profiles.json").write_text(json.dumps({
            "schema_version": 1, "rotation": [{"model": "m", "effort": "high"}],
            "profiles": {"qa": {"model": "m", "effort": "high"}}}),
            encoding="utf-8")
        package = self.export()
        before = _tree(self.dst)
        original = writer.Journal.write
        calls = {"n": 0}

        def flaky(journal, payload):
            calls["n"] += 1
            if calls["n"] == 2:
                raise writer.WriteError("注入第二文件写入失败")
            return original(journal, payload)

        with mock.patch.object(writer.Journal, "write", flaky):
            out = self.apply(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        after = {k: v for k, v in _tree(self.dst).items()
                 if not k.startswith("backups/")}
        expect = {k: v for k, v in before.items()
                  if not k.startswith("backups/")}
        self.assertEqual(after, expect)


if __name__ == "__main__":
    unittest.main()
