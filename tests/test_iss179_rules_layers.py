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

    def test_a_credential_shaped_rule_file_refuses_the_export(self):
        secret = "gh" + "p_" + "a" * 30
        (self.repo_layer / "worker.md").write_text(f"token {secret}\n",
                                                   encoding="utf-8")
        out = service.export(self.root, _doc(str(self.repo_layer)),
                             "config_export", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "credential_shape")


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


if __name__ == "__main__":
    unittest.main()
