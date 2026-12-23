"""#179: the rule layers travel with the config package, and never touch the global layer.

The issue's two criteria this file pins, as real requests or real files:

* **判据 1** — export → import into a clean directory → the rules are usable, and
  the diff is shown before anything is written.
* **判据 2** — after an import ``rules/charters/`` is untouched: only the two
  configured layers may be written, and a root pointing into this package's
  ``rules/`` is refused by name.

Why the whole-file write is exercised through its own module: a rule layer is a
**directory**, so the failure this ticket can introduce is "three files imported,
the fourth refused" — a state no single-file transaction can express. The
mid-write case below injects that failure rather than trusting the happy path.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import workbench_config_multiwrite as multiwrite
from super_agent import workbench_config_rules as rules
from super_agent import workbench_config_service as service
from super_agent import workbench_config_write as writer


def _doc(repo: str = "", project: str = "") -> dict:
    charter = {}
    if repo:
        charter["repo_root"] = repo
    if project:
        charter["project_root"] = project
    return {"schema_version": 1, "paths": {"state_dir": "data"}, "charter": charter}


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "wb"
        (self.root / "config").mkdir(parents=True)
        self.repo_layer = self.base / "layer-repo"
        self.project_layer = self.base / "layer-project"
        self.repo_layer.mkdir()
        self.project_layer.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestExportCarriesTheRules(_Base):
    """判据 1: the export promises 角色规则, and now carries them."""

    def test_the_export_carries_both_configured_layers(self):
        (self.repo_layer / "worker.md").write_text("# 工作仓层\n", encoding="utf-8")
        (self.project_layer / "qa.md").write_text("# 项目层\n", encoding="utf-8")
        doc = _doc(str(self.repo_layer), str(self.project_layer))
        out = service.export(self.root, doc, "config_export", {})
        self.assertTrue(out["ok"], out)
        package = json.loads(out["text"])
        self.assertEqual(sorted(package["rules"]), ["project", "repo"])
        self.assertEqual(package["rules"]["repo"]["worker.md"], "# 工作仓层\n")

    def test_the_global_layer_is_not_in_the_export(self):
        (self.repo_layer / "worker.md").write_text("# w\n", encoding="utf-8")
        out = service.export(self.root, _doc(str(self.repo_layer)),
                             "config_export", {})
        package = json.loads(out["text"])
        self.assertNotIn("global", package["rules"])
        self.assertNotIn("charters", json.dumps(package["rules"]))

    def test_an_unconfigured_layer_is_reported_not_silently_missing(self):
        out = service.export(self.root, _doc(str(self.repo_layer)),
                             "config_export", {})
        self.assertTrue(any("project 层未配置" in line for line in out["warnings"]),
                        out["warnings"])

    def test_a_credential_shaped_rule_file_is_a_finding(self):
        """SR cid 7385229416 §1: the package ships, the hit is reported."""
        secret = "gh" + "p_" + "a" * 30
        (self.repo_layer / "worker.md").write_text(f"token {secret}\n",
                                                   encoding="utf-8")
        out = service.export(self.root, _doc(str(self.repo_layer)),
                             "config_export", {})
        self.assertTrue(out["ok"], out)
        files = {row["file"] for row in out["evidence"]["findings"]}
        self.assertIn("rules/repo/worker.md", files)


class TestImportRoundTrip(_Base):
    """判据 1: a package imported into a clean deployment reproduces the rules."""

    def test_a_package_written_into_a_clean_layer_matches_the_source(self):
        (self.repo_layer / "worker.md").write_text("# 工作仓层\n", encoding="utf-8")
        (self.project_layer / "qa.md").write_text("# 项目层\n", encoding="utf-8")
        source = _doc(str(self.repo_layer), str(self.project_layer))
        package = json.loads(service.export(self.root, source,
                                            "config_export", {})["text"])

        clean_repo = self.base / "clean-repo"
        clean_project = self.base / "clean-project"
        clean_repo.mkdir()
        clean_project.mkdir()
        target = _doc(str(clean_repo), str(clean_project))

        made = service.apply(self.root, target, "rules_import",
                             {"rules": package["rules"], "confirm": True})
        self.assertTrue(made["ok"], made)
        self.assertEqual((clean_repo / "worker.md").read_text("utf-8"),
                         "# 工作仓层\n")
        self.assertEqual((clean_project / "qa.md").read_text("utf-8"), "# 项目层\n")
        self.assertEqual(sorted(made["evidence"]["written"]),
                         ["project/qa.md", "repo/worker.md"])

    def test_a_preview_of_the_import_writes_nothing(self):
        doc = _doc(str(self.repo_layer))
        before = service.tree_state(self.root)
        made = service.preview(self.root, doc, "rules_import",
                               {"rules": {"repo": {"a.md": "# A\n"}}})
        self.assertTrue(made["ok"], made)
        self.assertEqual(before, service.tree_state(self.root))
        self.assertEqual(list(self.repo_layer.glob("*.md")), [])


class TestGlobalLayerUntouched(_Base):
    """判据 2: the import may not reach this package's own rules/."""

    def test_a_root_inside_the_global_layer_is_refused(self):
        made = service.preview(self.root, _doc(), "charter_repo_root_update",
                               {"repo_root": str(rules.GLOBAL_RULES)})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "bad_root")
        self.assertIn("判据 2", made["errors"][0])

    def test_a_third_layer_name_is_refused(self):
        made = service.preview(self.root, _doc(str(self.repo_layer)), "rules_import",
                               {"rules": {"global": {"x.md": "# x\n"}}})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "rules_required")

    def test_a_nested_or_traversing_name_is_refused(self):
        for bad in ("../escape.md", "sub/x.md", "no-extension"):
            made = service.preview(self.root, _doc(str(self.repo_layer)),
                                   "rules_import",
                                   {"rules": {"repo": {bad: "# x\n"}}})
            self.assertFalse(made["ok"], bad)
            self.assertEqual(made["code"], "bad_rule_file", bad)

    def test_an_import_without_a_configured_root_says_so(self):
        made = service.preview(self.root, _doc(), "rules_import",
                               {"rules": {"repo": {"a.md": "# A\n"}}})
        self.assertFalse(made["ok"])
        self.assertIn("charter.repo_root", made["errors"][0])


class TestMultiFileTransaction(_Base):
    """A layer is a directory: half-imported is the state this module forbids."""

    def test_an_unwritable_target_stops_the_whole_import_before_any_write(self):
        blocker = self.base / "blocker"
        blocker.write_text("x", encoding="utf-8")
        made = multiwrite.write_many(
            [{"rel": "repo/a.md", "path": str(self.repo_layer / "a.md"), "text": "# A"},
             {"rel": "repo/b.md", "path": str(blocker / "b.md"), "text": "# B"}],
            root=self.root, label="rules-import")
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "target_unwritable")
        self.assertFalse((self.repo_layer / "a.md").exists(),
                         "预检失败后仍有文件被写入")

    def test_a_failure_mid_write_rolls_every_file_back(self):
        real = writer.Journal.write
        calls = {"n": 0}

        def flaky(journal, text):
            calls["n"] += 1
            if calls["n"] == 2:
                raise writer.WriteError("模拟第二个文件写入失败")
            return real(journal, text)

        writer.Journal.write = flaky
        try:
            made = multiwrite.write_many(
                [{"rel": "repo/a.md", "path": str(self.repo_layer / "a.md"),
                  "text": "# A"},
                 {"rel": "repo/b.md", "path": str(self.repo_layer / "b.md"),
                  "text": "# B"}],
                root=self.root, label="rules-import")
        finally:
            writer.Journal.write = real
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "write_failed")
        self.assertFalse((self.repo_layer / "a.md").exists(), "第一个文件未回滚")
        self.assertFalse((self.repo_layer / "b.md").exists())

    def test_a_snapshot_is_kept_for_the_operator(self):
        multiwrite.write_many(
            [{"rel": "repo/a.md", "path": str(self.repo_layer / "a.md"), "text": "# A"}],
            root=self.root, label="rules-import")
        snapshots = list((self.root / "backups").glob("config-*-rules-import-*"))
        self.assertEqual(len(snapshots), 1, snapshots)


class TestLayerView(_Base):
    """The read-only operation: which files each role reads, and the apply refusal."""

    def test_the_view_lists_the_files_in_the_layer(self):
        (self.repo_layer / "worker.md").write_text("# w\n", encoding="utf-8")
        out = service.export(self.root, _doc(str(self.repo_layer)),
                             "charter_layers_view", {})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["evidence"]["layer_files"]["repo"], ["worker.md"])
        names = {row["name"] for row in out["evidence"]["rows"]}
        self.assertIn("wk-config-centre", names)

    def test_a_project_bound_role_gets_four_layers(self):
        (self.repo_layer / "worker.md").write_text("# w\n", encoding="utf-8")
        (self.project_layer / "worker.md").write_text("# p\n", encoding="utf-8")
        out = service.export(
            self.root, _doc(str(self.repo_layer), str(self.project_layer)),
            "charter_layers_view", {})
        rows = {row["name"]: row for row in out["evidence"]["rows"]}
        self.assertEqual(rows["wk-config-centre"]["layers"], 4)
        self.assertEqual(rows["supervisor-config-centre"]["layers"], 2)

    def test_apply_on_the_read_only_view_is_refused(self):
        made = service.apply(self.root, _doc(), "charter_layers_view",
                             {"confirm": True})
        self.assertFalse(made["ok"])


class TestRootWrites(_Base):
    """The two root operations: one key each, and the layers they imply."""

    def test_setting_the_workbench_root_is_immediate_and_declares_the_key(self):
        made = service.preview(self.root, _doc(), "charter_repo_root_update",
                               {"repo_root": str(self.repo_layer)})
        self.assertTrue(made["ok"], made)
        self.assertEqual(made["evidence"]["restart"], "immediate")
        self.assertEqual(made["evidence"]["document"]["charter"]["repo_root"],
                         str(self.repo_layer))

    def test_an_unrelated_field_is_refused_rather_than_ignored(self):
        made = service.preview(self.root, _doc(), "charter_repo_root_update",
                               {"repo_root": "x", "project_root": "y"})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "unknown_field")

    def test_a_missing_directory_is_named(self):
        made = service.preview(self.root, _doc(), "charter_repo_root_update",
                               {"repo_root": str(self.base / "does-not-exist")})
        self.assertFalse(made["ok"])
        self.assertIn("目录不存在", made["errors"][0])


class TestPackageCompleteness(_Base):
    """正文 第 1–4 项: the package carries the whole configuration, and says what
    this machine must still do."""

    def test_the_model_profiles_table_travels(self):
        profiles = self.root / "config" / "model_profiles.json"
        profiles.write_text(json.dumps({"profiles": {"qa": {"model": "m"}}}),
                            encoding="utf-8")
        doc = _doc(str(self.repo_layer))
        doc["engine"] = {"model_profiles_path": "config/model_profiles.json"}
        out = service.export(self.root, doc, "config_export", {})
        self.assertTrue(out["ok"], out)
        package = json.loads(out["text"])
        self.assertIn("config/model_profiles.json", package["files"])
        self.assertEqual(package["files"]["config/model_profiles.json"]["profiles"],
                         {"qa": {"model": "m"}})

    def test_an_import_writes_every_file_of_the_package(self):
        table = self.root / "allowlist.json"
        table.write_text(json.dumps({"schema_version": 1, "projects": {}}),
                         encoding="utf-8")
        made = service.apply(self.root, _doc(), "config_import", {
            "files": {"config/agent.json": {"paths": {"state_dir": "data"}},
                      "allowlist.json": {"schema_version": 1,
                                         "projects": {"p": {"repo": "o/r",
                                                            "cwd": "."}}}},
            "confirm": True})
        self.assertTrue(made["ok"], made)
        written = json.loads(table.read_text(encoding="utf-8"))
        self.assertIn("p", written["projects"],
                      "包内第二个文件没有被导入")

    def test_the_apply_reports_a_migration_checklist(self):
        made = service.apply(self.root, _doc(), "config_import", {
            "files": {"config/agent.json": {"paths": {"state_dir": "data"}}},
            "confirm": True})
        self.assertTrue(made["ok"], made)
        items = {row["item"] for row in made["evidence"]["migration"]}
        self.assertIn("auth/", items)
        self.assertIn("引擎重启", items)

    def test_a_path_that_does_not_exist_here_is_marked_not_stated(self):
        rows = service.export(self.root, _doc(str(self.base / "elsewhere")),
                             "charter_layers_view", {})["evidence"]["migration"]
        repo = next(row for row in rows if row["item"] == "charter.repo_root")
        self.assertEqual(repo["state"], "warn")
        self.assertIn("按新机器实际改", repo["note"])

    def test_a_non_import_apply_carries_no_checklist(self):
        made = service.apply(self.root, _doc(), "display_tz_update",
                             {"display_tz": "UTC", "confirm": True})
        self.assertTrue(made["ok"], made)
        self.assertNotIn("migration", made["evidence"])


class TestQaReturn(_Base):
    """cid 7385400228: every P0/P1 runs through **apply**, not only preview.

    The first delivery tested 24 preview cases and no apply, which is exactly how
    "both root writes can never be saved" stayed invisible.
    """

    def preview(self, operation, body):
        return service.preview(self.root, _doc(), operation, body)

    def _apply(self, operation, body):
        return service.apply(self.root, _doc(), operation, {**body, "confirm": True})

    # ---------------------------------------------------------------- P0-1
    def test_p0_1_a_root_write_with_confirm_actually_lands(self):
        made = self._apply("charter_repo_root_update",
                           {"repo_root": str(self.repo_layer)})
        self.assertTrue(made["ok"], made)
        written = json.loads((self.root / "config" / "agent.json").read_text("utf-8"))
        self.assertEqual(written["charter"]["repo_root"], str(self.repo_layer))

    def test_p0_1_project_root_lands_too(self):
        made = self._apply("charter_project_root_update",
                           {"project_root": str(self.project_layer)})
        self.assertTrue(made["ok"], made)

    def test_p0_1_confirm_is_not_counted_as_an_extra_field(self):
        made = self.preview("charter_repo_root_update",
                            {"repo_root": str(self.repo_layer)})
        self.assertNotEqual(made.get("code"), "unknown_field", made)

    # ---------------------------------------------------------------- P0-2
    def test_p0_2_a_name_outside_the_root_is_refused(self):
        made = self._apply("config_import",
                           {"files": {"config/agent.json": {},
                                      "../escape.json": {"x": 1}}})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "forbidden_member")
        self.assertFalse((self.base / "escape.json").exists())

    def test_p0_2_an_absolute_name_is_refused(self):
        outside = Path(self.base.parent) / "abs-escape.json"
        made = self._apply("config_import",
                           {"files": {"config/agent.json": {},
                                      str(outside): {"x": 1}}})
        self.assertFalse(made["ok"])
        self.assertFalse(outside.exists())

    # ---------------------------------------------------------------- P0-3
    def test_p0_3_a_traversing_name_cannot_reach_auth(self):
        made = self._apply("config_import",
                           {"files": {"x/../auth/github.env": "dG9rZW4="},
                            "include_sensitive": True})
        self.assertTrue(made["ok"], made)
        self.assertTrue((self.root / "auth" / "github.env").is_file())
        self.assertFalse((self.root / "x").exists())

    # ---------------------------------------------------------------- P0-4
    def test_p0_4_a_package_restores_its_rules_section(self):
        (self.repo_layer / "worker.md").write_text("# w\n", encoding="utf-8")
        doc = _doc(str(self.repo_layer))
        package = json.loads(service.export(self.root, doc,
                                            "config_export", {})["text"])
        clean = self.base / "clean-repo"
        clean.mkdir()
        target = _doc(str(clean))
        made = service.apply(self.root, target, "config_import",
                             {"files": package["files"],
                              "rules": package["rules"], "confirm": True})
        self.assertTrue(made["ok"], made)
        self.assertEqual((clean / "worker.md").read_text("utf-8"), "# w\n")

    # ---------------------------------------------------------------- P0-5
    def test_p0_5_auth_travels_and_is_restored(self):
        (self.root / "auth" / "qa").mkdir(parents=True)
        (self.root / "auth" / "qa" / "github.env").write_text(
            "GITHUB_TOKEN_FILE=pointer\n", encoding="utf-8")
        package = json.loads(service.export(self.root, _doc(),
                                            "config_export",
                                            {"include_sensitive": True})["text"])
        self.assertIn("auth/qa/github.env", package["auth"])
        self.assertIn("明文凭据", package["readme"])
        target = self.base / "fresh"
        (target / "config").mkdir(parents=True)
        made = service.apply(target, _doc(), "config_import",
                             {"files": package["files"], "auth": package["auth"],
                              "include_sensitive": True, "confirm": True})
        self.assertTrue(made["ok"], made)
        restored = target / "auth" / "qa" / "github.env"
        self.assertEqual(restored.read_text("utf-8"), "GITHUB_TOKEN_FILE=pointer\n")

    def test_p0_5_a_binary_credential_survives_the_round_trip(self):
        blob = bytes(range(256))
        (self.root / "auth").mkdir(parents=True)
        (self.root / "auth" / "key.bin").write_bytes(blob)
        package = json.loads(service.export(self.root, _doc(),
                                            "config_export",
                                            {"include_sensitive": True})["text"])
        target = self.base / "fresh2"
        (target / "config").mkdir(parents=True)
        made = service.apply(target, _doc(), "config_import",
                             {"files": package["files"], "auth": package["auth"],
                              "include_sensitive": True, "confirm": True})
        self.assertTrue(made["ok"], made)
        self.assertEqual((target / "auth" / "key.bin").read_bytes(), blob)

    # ---------------------------------------------------------------- P1-1
    def test_p1_1_a_relative_path_is_read_against_the_root(self):
        (self.root / "only_here").mkdir()
        rows = service.export(self.root, {"paths": {"state_dir": "only_here"}},
                              "charter_layers_view", {})["evidence"]["migration"]
        row = next(r for r in rows if r["item"] == "paths.state_dir")
        self.assertEqual(row["state"], "ok", row)

    # ---------------------------------------------------------------- P1-2
    def test_p1_2_a_refused_import_leaves_no_directory_behind(self):
        blocker = self.base / "blocker"
        blocker.write_text("x", encoding="utf-8")
        made = multiwrite.write_many(
            [{"rel": "repo/a.md", "path": str(self.base / "newlayer" / "a.md"),
              "text": "# A"},
             {"rel": "repo/b.md", "path": str(blocker / "b.md"), "text": "# B"}],
            root=self.root, label="t")
        self.assertFalse(made["ok"])
        self.assertFalse((self.base / "newlayer").exists())

    # ---------------------------------------------------------------- P1-3
    def test_p1_3_the_badge_matches_the_apply_class(self):
        from super_agent import workbench_ui_config_page as page

        classes = page.restart_classes(_doc(str(self.repo_layer)))
        made = self._apply("charter_repo_root_update",
                           {"repo_root": str(self.repo_layer)})
        self.assertTrue(made["ok"], made)
        self.assertEqual(classes["charter_repo_root_update"],
                         made["evidence"]["restart"])

    # ---------------------------------------------------------------- P1-4
    def test_p1_4_the_layer_read_has_one_entry(self):
        from super_agent import workbench_config_charter as charter_ops

        self.assertFalse(hasattr(charter_ops, "charter_layers_view"),
                         "层视图的重复 planner 应已删除")
        self.assertTrue(service.export(self.root, _doc(),
                                       "charter_layers_view", {})["ok"])

    # ---------------------------------------------------------------- P1-5
    def test_p1_5_the_inventory_table_covers_every_item(self):
        from super_agent import workbench_config_charter as inventory

        table = inventory.rows(service.OPERATIONS, service.READ_ONLY_OPERATIONS)
        self.assertEqual(inventory.summary(table)["gap"], 0, table)
        self.assertEqual(len(table), 12)


class TestR3NarrowRepair(_Base):
    """cid 7386129629: the two paths that had no case — and that is why they broke.

    Both are ``config_import`` shapes the r2 suite never exercised: a package with
    **no JSON document** (rules only), and a package whose config points at a
    credential file. The first wrote into this repository's ``rules/``; the second
    left a new machine unable to read the token it had just imported.
    """

    # ---------------------------------------------------------------- P0-A
    def test_p0_a_a_rules_only_package_cannot_write_into_the_global_layer(self):
        from super_agent import workbench_config_rules as rules

        made = service.apply(self.root, {"charter": {"repo_root": str(rules.GLOBAL_RULES)}},
                             "config_import",
                             {"rules": {"repo": {"qa_probe.md": "# x"}},
                              "confirm": True})
        self.assertFalse(made["ok"], made)
        self.assertEqual(made["code"], "global_layer_refused")
        self.assertFalse((rules.GLOBAL_RULES / "qa_probe.md").exists(),
                         "全局层被写入了")

    def test_p0_a_a_third_layer_name_is_refused_on_the_rules_only_path(self):
        made = service.preview(self.root,
                               {"charter": {"repo_root": str(self.repo_layer)}},
                               "config_import",
                               {"rules": {"global": {"x.md": "# x"}}})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "bad_rules")

    def test_p0_a_a_rules_only_package_still_writes_the_two_layers(self):
        made = service.apply(self.root,
                             {"charter": {"repo_root": str(self.repo_layer)}},
                             "config_import",
                             {"rules": {"repo": {"worker.md": "# x\n"}},
                              "confirm": True})
        self.assertTrue(made["ok"], made)
        self.assertEqual((self.repo_layer / "worker.md").read_text("utf-8"), "# x\n")
        self.assertIn("repo/worker.md", made["evidence"]["written"])

    # ---------------------------------------------------------------- P0-B
    def test_p0_b_the_token_pointer_survives_as_a_relative_path(self):
        (self.root / "auth").mkdir(parents=True)
        (self.root / "auth" / "github.env").write_text("GITHUB_TOKEN=dummy\n",
                                                       encoding="utf-8")
        doc = _doc()
        doc["github"] = {"token_file": "auth/github.env"}
        doc["engine"] = {"workbench_root": str(self.root)}
        (self.root / "config" / "agent.json").write_text(json.dumps(doc),
                                                         encoding="utf-8")
        package = json.loads(service.export(self.root, doc,
                                            "config_export", {})["text"])
        pointer = package["files"]["config/agent.json"]["github"]["token_file"]
        self.assertEqual(pointer, "auth/github.env")

    def test_p0_b_an_absolute_path_from_another_machine_keeps_its_auth_tail(self):
        (self.root / "auth").mkdir(parents=True)
        (self.root / "auth" / "github.env").write_text("GITHUB_TOKEN=dummy\n",
                                                       encoding="utf-8")
        doc = _doc()
        doc["github"] = {"token_file": str(self.root / "auth" / "github.env")}
        (self.root / "config" / "agent.json").write_text(json.dumps(doc),
                                                         encoding="utf-8")
        package = json.loads(service.export(self.root, doc,
                                            "config_export", {})["text"])
        pointer = package["files"]["config/agent.json"]["github"]["token_file"]
        self.assertEqual(pointer, "auth/github.env")

    # ---------------------------------------------------------------- P1
    def test_p1_the_checklist_no_longer_cites_the_repealed_red_line(self):
        from super_agent import workbench_config_charter as charter_ops

        rows = charter_ops.migration_checklist(self.root, _doc())
        auth = next(row for row in rows if row["item"] == "auth/")
        self.assertNotIn("红线", auth["note"])
        self.assertNotIn("README", auth["note"])

    def test_p1_a_chmod_that_did_not_take_is_a_warning(self):
        from super_agent import workbench_config_multiwrite as mw

        self.assertEqual(mw._restrict(self.root), "")   # both outcomes are strings
        note = mw._restrict(self.base / "does-not-exist")
        self.assertTrue(note, "失败时必须给出一句可读的原因")


if __name__ == "__main__":
    unittest.main()
