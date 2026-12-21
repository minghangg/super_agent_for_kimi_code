"""#151 P3: the recycle bin's address, its four consumers, and its six criteria.

The bin is the one item in #151 that is a **new capability** rather than a form:
four places spelled ``<root>/trash`` separately, and the user asked for one
configurable address shared by every project. So the cases here follow the value
through each consumer instead of checking the parse alone — a parser that works
while the backup still excludes the wrong directory is the failure this file is
written against.

Mapping (正文 P3 硬判据 → case):

1 unconfigured ⇒ root .......... ``TestDefault.test_criterion_1``
2 four consumers follow ....... ``TestConsumers``
3 global, not per project ..... ``TestConsumers.test_criterion_3``
4 external bin breaks no backup ``TestConsumers.test_criterion_4``
5 unreadable bin is loud ...... ``TestLoud``
6 warns inside a project's cwd  ``TestLoud.test_criterion_6``
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import (
    workbench_archive,
    workbench_backup_create,
    workbench_backup_plan,
    workbench_layout,
    workbench_service,
    workbench_trash,
)

AGENT = {"schema_version": 1, "paths": {"state_dir": "data"}}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        workbench_service.init(str(self.root))
        self.addCleanup(self._tmp.cleanup)

    def configure(self, **paths) -> None:
        path = self.root / "config" / "agent.json"
        doc = json.loads(path.read_text("utf-8"))
        doc.setdefault("paths", {}).update(paths)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def document(self) -> dict:
        return json.loads((self.root / "config" / "agent.json").read_text("utf-8"))

    def inspect(self) -> dict:
        return workbench_service.inspect(self.root)

    def preview(self, operation: str, body: dict):
        """One plan, straight through the service — no port needed for a P3 case."""
        from super_agent import workbench_config_service as service

        out = service.preview(self.root, self.document(), operation, body)
        return (200 if out["ok"] else 400), out


class TestDefault(_Base):
    """判据 1: no key means ``<root>/trash``, and the source says why."""

    def test_criterion_1_unconfigured_uses_the_root_trash(self):
        path, source = workbench_layout.trash_dir(self.root, self.document())
        self.assertEqual(path, self.root / "trash")
        self.assertEqual(source, workbench_trash.SOURCE_DEFAULT)

    def test_criterion_1_inspect_shows_the_path_and_the_source(self):
        trash = self.inspect()["evidence"]["trash"]
        self.assertEqual(Path(trash["path"]), self.root / "trash")
        self.assertEqual(trash["source"], "default")

    def test_init_creates_the_default_bin(self):
        self.assertTrue((self.root / "trash").is_dir())
        self.assertNotIn("trash", workbench_layout.DIRS,
                         "trash 不再是布局条目：地址可配置（#151 P3）")

    def test_a_relative_value_anchors_at_the_root_not_the_cwd(self):
        self.configure(trash_root="recycle")
        path, source = workbench_layout.trash_dir(self.root, self.document())
        self.assertEqual(path, self.root / "recycle")
        self.assertEqual(source, workbench_trash.SOURCE_CONFIG)


class TestConsumers(_Base):
    """判据 2/3/4: every consumer follows the configured address."""

    def test_criterion_2_inspect_reports_the_configured_path(self):
        external = Path(self._tmp.name) / "bin"
        external.mkdir()
        self.configure(trash_root=str(external))
        trash = self.inspect()["evidence"]["trash"]
        self.assertEqual(Path(trash["path"]), external)
        self.assertEqual(trash["source"], "config")

    def test_criterion_2_the_archive_scanner_reads_the_configured_bin(self):
        external = Path(self._tmp.name) / "bin"
        external.mkdir()
        (external / "diag.py").write_text("print('x')\n", encoding="utf-8")
        self.configure(trash_root=str(external))
        out = workbench_archive.archive_scan("artifacts", root=self.root)
        self.assertEqual(Path(out["evidence"]["source"]), external.resolve())
        self.assertEqual(out["evidence"]["counts"]["files"], 1)

    def test_criterion_2_the_archive_scanner_still_reads_the_root_by_default(self):
        (self.root / "trash" / "diag.py").write_text("print('x')\n", encoding="utf-8")
        out = workbench_archive.archive_scan("artifacts", root=self.root)
        self.assertEqual(Path(out["evidence"]["source"]), (self.root / "trash").resolve())

    def test_criterion_2_the_backup_excludes_the_configured_path(self):
        self.configure(trash_root="recycle")
        (self.root / "recycle").mkdir()
        (self.root / "recycle" / "scratch.txt").write_text("x", encoding="utf-8")
        included, _dirs, excluded = workbench_backup_plan.walk(
            self.root, trash_path=workbench_backup_create.trash_rel(self.root))
        self.assertNotIn("recycle/scratch.txt", included)
        self.assertIn(("recycle/", "recycle_bin"), excluded)

    def test_p0_4_a_same_named_business_directory_is_still_packed(self):
        """QA P0-4: a bin called ``bin`` must not drop every other ``bin/``."""
        (self.root / "data" / "projects" / "bin").mkdir(parents=True)
        business = self.root / "data" / "projects" / "bin" / "REAL.txt"
        business.write_text("real business data", encoding="utf-8")
        (self.root / "bin").mkdir()
        self.configure(trash_root="bin")
        included, _dirs, excluded = workbench_backup_plan.walk(
            self.root, trash_path=workbench_backup_create.trash_rel(self.root))
        self.assertIn("data/projects/bin/REAL.txt", included,
                      "同名业务目录被当成回收站排除了")
        self.assertIn(("bin/", "recycle_bin"), excluded)

    def test_p0_4_a_bin_over_a_packed_directory_is_refused(self):
        """QA P0-4: pointing the bin at ``data/`` would drop the runtime state."""
        status, out = self.preview("trash_root_update",
                                   {"trash_root": str(self.root / "data")})
        self.assertNotEqual(status, 200, out)
        self.assertEqual(out["code"], "trash_over_packed")

    def test_criterion_2_the_doctor_line_names_the_path_and_source(self):
        from super_agent import cli_workbench

        external = Path(self._tmp.name) / "bin"
        external.mkdir()
        self.configure(trash_root=str(external))
        import os

        from super_agent import agent_config

        saved = os.environ.get("SAFKC_WORKBENCH")
        os.environ["SAFKC_WORKBENCH"] = str(self.root)
        agent_config._reset_cache()
        try:
            line = cli_workbench.workbench_line()[0]
        finally:
            if saved is None:
                os.environ.pop("SAFKC_WORKBENCH", None)
            else:
                os.environ["SAFKC_WORKBENCH"] = saved
            agent_config._reset_cache()
        self.assertIn(f"trash={external}", line)
        self.assertIn("trash_source=config", line)

    def test_criterion_3_the_allowlist_carries_no_trash_field(self):
        """The bin is global: a per-project key would be a second answer."""
        from super_agent import allowlist

        with self.assertRaises(allowlist.AllowlistError):
            allowlist.validate({
                "schema_version": 1,
                "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                "projects": {"p": {"repo": "o/r", "cwd": ".", "trash_root": "D:/x"}},
            })
        self.assertNotIn("trash", json.dumps(workbench_layout.ALLOWLIST_FLOOR))

    def test_criterion_4_an_external_bin_is_not_in_the_backup(self):
        external = Path(self._tmp.name) / "outside-bin"
        external.mkdir()
        (external / "junk.txt").write_text("x", encoding="utf-8")
        self.configure(trash_root=str(external))
        out = workbench_backup_create.create(self.root, mode="full")
        self.assertTrue(out["ok"], out)
        manifest = json.loads(
            (Path(out["evidence"]["package"]) / "manifest.json").read_text("utf-8"))
        listed = [row["path"] for row in manifest["files"]]
        self.assertNotIn("junk.txt", listed)


class TestLoud(_Base):
    """判据 5/6: a bad address is a WARN, and a bin inside a project's cwd says so."""

    def test_criterion_5_a_missing_bin_is_reported_not_silently_empty(self):
        self.configure(trash_root=str(Path(self._tmp.name) / "nope"))
        inspection = self.inspect()
        trash = inspection["evidence"]["trash"]
        self.assertFalse(trash["exists"])
        self.assertIn("不存在", trash["problem"])
        self.assertTrue(any("回收站" in line for line in inspection["warnings"]),
                        inspection["warnings"])

    def test_criterion_5_a_bin_that_is_a_file_is_reported(self):
        target = Path(self._tmp.name) / "afile"
        target.write_text("x", encoding="utf-8")
        self.configure(trash_root=str(target))
        trash = self.inspect()["evidence"]["trash"]
        self.assertIn("不是目录", trash["problem"])

    def test_criterion_5_probe_reports_writability(self):
        verdict = workbench_trash.probe(self.root / "trash")
        self.assertTrue(verdict["exists"])
        self.assertTrue(verdict["is_dir"])
        self.assertTrue(verdict["writable"])
        self.assertEqual(verdict["problem"], "")

    def test_criterion_6_a_bin_inside_a_project_cwd_is_warned(self):
        """判据 6 is a **preview** rule: the write path warns, because the design
        document's 「不进入项目 Git 工作树」 is about a person choosing an address."""
        cwd = self.root / "cwd-of-project"
        cwd.mkdir()
        target = cwd / "bin"
        (self.root / "allowlist.json").write_text(json.dumps({
            "schema_version": 1,
            "defaults": {"mode": "observe", "creation_mode": "pm_created"},
            "projects": {"p": {"repo": "owner/p", "cwd": str(cwd)}},
        }), encoding="utf-8")
        status, out = self.preview("trash_root_update", {"trash_root": str(target)})
        self.assertEqual(status, 200, out)
        joined = " ".join(out["evidence"]["warnings"])
        self.assertIn("Git 工作树", joined)

    def test_a_bin_outside_every_cwd_is_not_warned_about(self):
        external = Path(self._tmp.name) / "outside"
        external.mkdir()
        status, out = self.preview("trash_root_update",
                                   {"trash_root": str(external)})
        self.assertEqual(status, 200, out)
        self.assertNotIn("Git 工作树", " ".join(out["evidence"]["warnings"]))


class TestNoMigration(_Base):
    """边界: changing the address moves nothing — old content stays where it is."""

    def test_old_content_is_left_in_place(self):
        (self.root / "trash" / "old.log").write_text("keep\n", encoding="utf-8")
        external = Path(self._tmp.name) / "new-bin"
        external.mkdir()
        self.configure(trash_root=str(external))
        self.assertTrue((self.root / "trash" / "old.log").is_file())
        self.assertFalse((external / "old.log").exists())
