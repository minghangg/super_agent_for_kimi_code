"""#161: the retention commands, one class per hard criterion.

Why this file exists
--------------------
The Issue lists ten criteria across two halves, and each one is a behaviour an
operator depends on rather than a function that exists — so each is one class
below, driven through ``cli.main([...])`` where a script would drive it. A
service-level case cannot see a command that was never registered, which this
project paid for in 里程碑 1 and 2a.

Ten criteria, one class each:

1. ``ScanIsReadOnly``               -- ``archive-scan --expired`` changes no
   ``(mtime_ns, size)`` anywhere in the tree.
2. ``PinnedIsNeverListed``          -- a pinned batch past its window is absent.
3. ``DeletionNeedsConfirmation``    -- no ``--confirm`` ⇒ rc≠0, files untouched;
   there is no ``--all`` on either command.
4. ``MarkComesBeforeDelete``        -- after a prune the index says
   ``deleted_at`` and the directory is gone.
5. ``TheWindowIsConfigurable``      -- ``retention.evidence=1`` puts yesterday's
   batch in the list; the recorded value is not what decides.
6. ``UnconfiguredKeepsTheDefaults`` -- no ``retention`` section ⇒ 7/30/None.
7. ``BackupIsNeverAutoDeleted``     -- over the cap only lists; nothing is
   removed until ``--confirm`` with a listed name.
8. ``TheListingCarriesSizeAndDate`` -- each candidate has path, bytes, stamp.
9. ``ConfirmationTrimsToTheCap``    -- after deleting, the total is at or below
   the cap.
10. ``OnlyVerifiedPackagesQualify`` -- a package failing ``backup_verify`` never
   appears as a candidate.

Plus ``TheDeletePathsLiveInTwoModules``: the archive writer and apply modules
still hold no delete call, so #81's own assertion keeps passing.

Run: ``python -m pytest tests/test_iss161_retention.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from super_agent import (
    agent_config,
    cli,
    workbench_archive_index,
    workbench_backup_create,
    workbench_backup_prune,
    workbench_result,
    workbench_root,
    workbench_service,
)

#: The keys every service answer must carry.
SHAPE = set(workbench_result.KEYS)

#: One day, in the units the index records.
DAY = 86400


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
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

    # ---------------------------------------------------------------- helpers
    def root(self, name="wb") -> Path:
        base = self.tmp / name
        workbench_service.init(str(base))
        (base / "handoff" / "iss1.md").write_text("# ISS-1\n", encoding="utf-8")
        return base

    def archived(self, base: Path, *, policy=None) -> dict:
        """Archive ``handoff`` once and return the batch row from the index."""
        plan = workbench_service.archive_scan("issues", root=str(base))
        self.assertTrue(plan["ok"], plan["errors"])
        if policy:
            plan["plan"]["policy"] = policy
        out = workbench_service.archive_apply(plan)
        self.assertTrue(out["ok"], out["errors"])
        doc, _problem = workbench_archive_index.load(base)
        return doc["batches"][-1]

    def age(self, base: Path, archive_id: str, days: int) -> None:
        """Rewrite one batch's ``created_at`` to ``days`` ago (UTC, like the writer)."""
        doc, problem = workbench_archive_index.load(base)
        self.assertEqual(problem, "")
        when = workbench_archive_index.stamp(time.time() - days * DAY)
        for row in doc["batches"]:
            if row["archive_id"] == archive_id:
                row["created_at"] = when
        path = workbench_archive_index.index_path(base)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1,
                                   sort_keys=True) + "\n", encoding="utf-8")

    def configure(self, base: Path, **sections) -> None:
        """Merge sections into the root's ``config/agent.json``."""
        path = base / "config" / "agent.json"
        doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        doc.update(sections)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")

    def tree(self, base: Path) -> dict:
        """``rel -> (mtime_ns, size)`` for every file: 硬判据 1's comparison."""
        return {p.relative_to(base).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size)
                for p in base.rglob("*") if p.is_file()}

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class ScanIsReadOnly(_Base):
    """硬判据 1: 到期扫描只读，整树 (mtime_ns, size) 全等。"""

    def test_the_scan_changes_nothing(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        before = self.tree(base)
        rc, out, err = self.run_cli(
            ["archive-scan", "--expired", "--root", str(base)])
        self.assertEqual(rc, 0, err)
        self.assertIn("expired", out)
        self.assertEqual(self.tree(base), before, "扫描改动了文件树")

    def test_the_scan_reports_size_and_path(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        out = workbench_service.archive_scan_expired(root=str(base))
        self.assertTrue(out["ok"], out["errors"])
        candidate = out["evidence"]["candidates"][0]
        self.assertEqual(candidate["archive_id"], row["archive_id"])
        self.assertEqual(candidate["bytes"], row["bytes"])
        self.assertIn("archive", candidate["target"])
        self.assertEqual(set(out), SHAPE)


class PinnedIsNeverListed(_Base):
    """硬判据 2: pinned 批次永不出现在到期列表。"""

    def test_a_pinned_batch_past_its_window_is_absent(self):
        base = self.root()
        row = self.archived(base, policy="pinned")
        self.age(base, row["archive_id"], 3650)      # ten years
        out = workbench_service.archive_scan_expired(root=str(base))
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["candidates"], [])
        self.assertEqual(out["evidence"]["count"], 0)

    def test_a_pinned_batch_cannot_be_pruned_even_when_named(self):
        base = self.root()
        row = self.archived(base, policy="pinned")
        self.age(base, row["archive_id"], 3650)
        rc, _out, err = self.run_cli(
            ["archive-prune", "--confirm", "--batch", row["archive_id"],
             "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("not_expired", err)
        self.assertTrue(Path(row["target"]).is_dir(), "pinned 批次被删了")


class DeletionNeedsConfirmation(_Base):
    """硬判据 3: 不带 --confirm ⇒ rc≠0，文件不动；不提供 --all。"""

    def test_without_confirm_the_files_stay(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        before = self.tree(base)
        rc, _out, err = self.run_cli(
            ["archive-prune", "--batch", row["archive_id"], "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("confirm_required", err)
        self.assertEqual(self.tree(base), before)

    def test_there_is_no_all_flag_on_either_command(self):
        from super_agent.cli_parser import build_parser

        parser = build_parser()
        sub = next(action for action in parser._actions
                   if getattr(action, "choices", None)
                   and "archive-prune" in action.choices).choices
        for command in ("archive-prune", "backup-prune"):
            flags = [option for action in sub[command]._actions
                     for option in action.option_strings]
            self.assertNotIn("--all", flags, f"{command} 提供了 --all")

    def test_a_batch_named_without_being_listed_is_refused(self):
        base = self.root()
        row = self.archived(base)
        # Still inside its window: naming it is not authority to delete it.
        rc, _out, err = self.run_cli(
            ["archive-prune", "--confirm", "--batch", row["archive_id"],
             "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("not_expired", err)
        self.assertTrue(Path(row["target"]).is_dir())


class MarkComesBeforeDelete(_Base):
    """硬判据 4: 删完后索引有 deleted_at，且文件不存在。"""

    def test_a_confirmed_prune_marks_then_removes(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        target = Path(row["target"])
        rc, out, err = self.run_cli(
            ["archive-prune", "--confirm", "--batch", row["archive_id"],
             "--root", str(base)])
        self.assertEqual(rc, 0, err)
        self.assertIn("prune ok", out)
        self.assertFalse(target.exists(), "批次目录还在")
        doc, _problem = workbench_archive_index.load(base)
        kept = next(item for item in doc["batches"]
                if item["archive_id"] == row["archive_id"])
        self.assertIn("deleted_at", kept)
        self.assertTrue(kept["deleted_at"])

    def test_the_mark_survives_a_later_archive_append(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        self.run_cli(["archive-prune", "--confirm", "--batch", row["archive_id"],
                      "--root", str(base)])
        # A second archive rewrites the index from ENTRY_KEYS; a key missing
        # from that tuple would drop deleted_at and resurrect the batch.
        (base / "handoff" / "iss2.md").write_text("# ISS-2\n", encoding="utf-8")
        self.archived(base)
        doc, _problem = workbench_archive_index.load(base)
        first = next(item for item in doc["batches"]
                 if item["archive_id"] == row["archive_id"])
        self.assertIn("deleted_at", first)

    def test_a_target_outside_the_archive_is_refused(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        outside = self.tmp / "not-archive"
        outside.mkdir()
        (outside / "keep.txt").write_text("x\n", encoding="utf-8")
        doc, _problem = workbench_archive_index.load(base)
        for item in doc["batches"]:
            if item["archive_id"] == row["archive_id"]:
                item["target"] = str(outside)
        workbench_archive_index.index_path(base).write_text(
            json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        rc, _out, err = self.run_cli(
            ["archive-prune", "--confirm", "--batch", row["archive_id"],
             "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("target_refused", err)
        self.assertTrue((outside / "keep.txt").is_file(), "归档区之外的目录被删了")


class TheWindowIsConfigurable(_Base):
    """硬判据 5: 改 retention.evidence=1 ⇒ 1 天前的批次出现在到期列表。"""

    def test_a_configured_window_overrides_the_recorded_days(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 2)
        listed = workbench_service.archive_scan_expired(root=str(base))
        self.assertEqual(listed["evidence"]["count"], 0, "30 天窗口内不该到期")
        self.configure(base, retention={"evidence": 1})
        listed = workbench_service.archive_scan_expired(root=str(base))
        self.assertTrue(listed["ok"], listed["errors"])
        self.assertEqual(listed["evidence"]["count"], 1)
        self.assertEqual(listed["evidence"]["candidates"][0]["days"], 1)
        self.assertEqual(listed["evidence"]["candidates"][0]["source"], "config")

    def test_a_configured_window_is_recorded_on_a_new_batch(self):
        base = self.root()
        self.configure(base, retention={"evidence": 1})
        row = self.archived(base)
        self.assertEqual(row["retention"]["days"], 1)


class UnconfiguredKeepsTheDefaults(_Base):
    """硬判据 6: 不写 retention 节 ⇒ 7／30／None 不变。"""

    def test_the_shipped_numbers_are_unchanged(self):
        base = self.root()
        doc, _problem = workbench_archive_index.load(base)
        self.assertEqual(doc["batches"], [])
        out = workbench_service.archive_scan_expired(root=str(base))
        self.assertEqual(out["evidence"]["limits"],
                         {"scratch": 7, "evidence": 30, "pinned": None})

    def test_a_pinned_batch_records_no_days(self):
        base = self.root()
        row = self.archived(base, policy="pinned")
        self.assertIsNone(row["retention"]["days"])

    def test_a_typo_in_the_section_is_refused_by_validate(self):
        from super_agent import config as config_mod

        for section, message in (
                ({"retention": {"evedence": 3}}, "不是保留策略"),
                ({"retention": {"pinned": 5}}, "pinned 只能是 null"),
                ({"retention": {"evidence": 0}}, ">= 1"),
                ({"backup": {"prune_mode": "auto"}}, "prune_mode"),
                ({"backup": {"max_total_gb": -1}}, "正数")):
            with self.assertRaises(config_mod.ConfigError, msg=str(section)) as ctx:
                config_mod.validate({**config_mod.DEFAULTS, **section})
            self.assertIn(message, str(ctx.exception))


class BackupIsNeverAutoDeleted(_Base):
    """硬判据 7: 超上限时只列出候选，不删文件。"""

    def packages(self, base: Path, count: int = 3) -> list[str]:
        """``count`` real packages of a known size, written by the real writer."""
        made = []
        for index in range(count):
            (base / "handoff" / f"rec{index}.md").write_text(
                f"# 记录 {index}\n" + "x" * 2000, encoding="utf-8")
            out = workbench_backup_create.create(base, mode="config_only")
            self.assertTrue(out["ok"], out["errors"])
            made.append(Path(out["evidence"]["package"]).name)
        return made

    def test_listing_deletes_nothing(self):
        base = self.root()
        names = self.packages(base)
        self.configure(base, backup={"max_total_gb": 0.000001})
        before = sorted(path.name for path in (base / "backups").iterdir()
                        if path.is_dir())
        rc, out, err = self.run_cli(["backup-prune", "--root", str(base)])
        self.assertEqual(rc, 0, err)
        self.assertIn("backups", out)
        after = sorted(path.name for path in (base / "backups").iterdir()
                       if path.is_dir())
        self.assertEqual(after, before, "列表阶段删了包")
        self.assertTrue(set(names) <= set(after))

    def test_naming_a_package_without_confirm_is_refused(self):
        base = self.root()
        names = self.packages(base, count=1)
        self.configure(base, backup={"max_total_gb": 0.000001})
        rc, _out, err = self.run_cli(
            ["backup-prune", "--package", names[0], "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("confirm_required", err)
        self.assertTrue((base / "backups" / names[0]).is_dir())

    def test_no_cap_means_no_candidates(self):
        base = self.root()
        self.packages(base, count=1)
        out = workbench_service.backup_plan(root=str(base))
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["code"], "no_cap")
        self.assertEqual(out["evidence"]["candidates"], [])


class TheListingCarriesSizeAndDate(_Base):
    """硬判据 8: 候选清单每项有路径、字节、创建时间。"""

    def test_each_candidate_is_complete(self):
        base = self.root()
        BackupIsNeverAutoDeleted.packages(self, base)
        self.configure(base, backup={"max_total_gb": 0.000001})
        out = workbench_service.backup_plan(root=str(base))
        self.assertTrue(out["evidence"]["candidates"], out)
        for row in out["evidence"]["candidates"]:
            self.assertTrue(row["name"])
            self.assertIsInstance(row["bytes"], int)
            self.assertGreater(row["bytes"], 0)
            self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2}T")


class ConfirmationTrimsToTheCap(_Base):
    """硬判据 9: 删完后总占用 ≤ 上限。"""

    def test_deleting_the_candidates_lands_under_the_cap(self):
        base = self.root()
        BackupIsNeverAutoDeleted.packages(self, base)
        self.configure(base, backup={"max_total_gb": 0.000003})
        out = workbench_service.backup_plan(root=str(base))
        cap = out["evidence"]["cap_bytes"]
        self.assertGreater(out["evidence"]["total_bytes"], cap)
        names = [row["name"] for row in out["evidence"]["candidates"]]
        self.assertTrue(names)
        rc, _out, err = self.run_cli(
            ["backup-prune", "--confirm", "--root", str(base)]
            + [item for name in names for item in ("--package", name)])
        self.assertEqual(rc, 0, err)
        after = workbench_service.backup_plan(root=str(base))
        self.assertLessEqual(after["evidence"]["total_bytes"], cap)

    def test_a_name_that_is_not_a_candidate_is_skipped(self):
        base = self.root()
        BackupIsNeverAutoDeleted.packages(self, base, count=3)
        # A cap of one byte puts every package over it, which is how the sizes
        # are read: the listing is the only public way to see them.
        self.configure(base, backup={"max_total_gb": 1e-9})
        everything = workbench_service.backup_plan(root=str(base))
        rows = everything["evidence"]["candidates"]
        self.assertGreaterEqual(len(rows), 2, everything["evidence"])
        newest = rows[-1]                      # sorted oldest first
        total = everything["evidence"]["total_bytes"]
        # Cap just below the total: the newest package then falls under it and is
        # *kept*, so naming it for deletion must be refused rather than obeyed.
        self.configure(base, backup={"max_total_gb": (total - newest["bytes"]) / 1024 ** 3})
        listed = workbench_service.backup_plan(root=str(base))
        self.assertIn(newest["name"], listed["evidence"]["keep"])
        self.assertNotIn(newest["name"],
                         {row["name"] for row in listed["evidence"]["candidates"]})
        out = workbench_service.backup_prune(root=str(base), names=[newest["name"]],
                                            confirm=True)
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["deleted"], [])
        self.assertEqual(out["evidence"]["skipped"][0]["reason"], "not_a_candidate")
        self.assertTrue((base / "backups" / newest["name"]).is_dir())


class OnlyVerifiedPackagesQualify(_Base):
    """硬判据 10: verify 未通过的包不进候选。"""

    def test_a_tampered_package_is_reported_not_offered(self):
        base = self.root()
        names = BackupIsNeverAutoDeleted.packages(self, base, count=2)
        broken = base / "backups" / names[0]
        victim = next(path for path in (broken / "files").rglob("*") if path.is_file())
        victim.write_text("tampered\n", encoding="utf-8")
        self.configure(base, backup={"max_total_gb": 0.000001})
        out = workbench_service.backup_plan(root=str(base))
        self.assertTrue(out["ok"], out["errors"])
        self.assertNotIn(names[0],
                         {row["name"] for row in out["evidence"]["candidates"]})
        self.assertIn(names[0],
                      {row["name"] for row in out["evidence"]["unverifiable"]})

    def test_a_tampered_package_named_for_deletion_is_skipped(self):
        base = self.root()
        names = BackupIsNeverAutoDeleted.packages(self, base, count=2)
        broken = base / "backups" / names[0]
        victim = next(path for path in (broken / "files").rglob("*") if path.is_file())
        victim.write_text("tampered\n", encoding="utf-8")
        self.configure(base, backup={"max_total_gb": 0.000001})
        out = workbench_backup_prune.prune(root=str(base), names=[names[0]],
                                           confirm=True)
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["deleted"], [])
        self.assertEqual(out["evidence"]["skipped"][0]["reason"], "not_a_candidate")
        self.assertTrue(broken.is_dir())


class TheDeletePathsLiveInTwoModules(_Base):
    """#81 硬判据 6 仍然成立：归档写入侧零删除调用。"""

    def test_the_archive_writers_still_hold_no_delete_call(self):
        from super_agent import workbench_archive_apply

        spellings = (".unlink(", "rmtree(", "os.remove(", ".rmdir(")
        for module in (workbench_archive_apply, workbench_archive_index):
            text = Path(module.__file__).read_text(encoding="utf-8")
            for spelling in spellings:
                self.assertNotIn(spelling, text,
                                 f"{Path(module.__file__).name} 含 {spelling}")


class TheCommandsAreWired(_Base):
    """Both commands exist, with the documented exit codes."""

    def test_an_unresolved_root_exits_two_for_prune(self):
        rc, _out, err = self.run_cli(["archive-prune", "--confirm",
                                      "--batch", "arch-x", "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("root_missing", err + _out)

    def test_the_expired_listing_is_json_shaped(self):
        base = self.root()
        rc, out, _err = self.run_cli(
            ["archive-scan", "--expired", "--root", str(base), "--json"])
        self.assertEqual(rc, 0)
        body = json.loads(out)
        self.assertEqual(set(body), SHAPE)
        self.assertEqual(body["evidence"]["count"], 0)


class InvalidConfigurationIsRefused(_Base):
    """QA 7301275750 P0-1/P0-2: 非法值必须在入口被拒，不进 int()，不固化成记录。"""

    def test_a_negative_cap_lists_no_backup(self):
        base = self.root()
        BackupIsNeverAutoDeleted.packages(self, base, count=2)
        self.configure(base, backup={"max_total_gb": -1})
        out = workbench_service.backup_plan(root=str(base))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "config_unreadable")
        self.assertEqual(out["evidence"].get("candidates", []), [])

    def test_a_negative_cap_cannot_delete_anything(self):
        base = self.root()
        names = BackupIsNeverAutoDeleted.packages(self, base, count=2)
        self.configure(base, backup={"max_total_gb": -1})
        rc, _out, err = self.run_cli(
            ["backup-prune", "--confirm", "--package", names[0], "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("config_unreadable", err)
        for name in names:
            self.assertTrue((base / "backups" / name).is_dir(), f"{name} 被删了")

    def test_zero_and_bool_are_refused_the_same_way(self):
        base = self.root()
        BackupIsNeverAutoDeleted.packages(self, base, count=1)
        for value in (0, -0.001, True, "abc"):
            self.configure(base, backup={"max_total_gb": value})
            out = workbench_service.backup_plan(root=str(base))
            self.assertFalse(out["ok"], f"max_total_gb={value!r} 未被拒")
            self.assertEqual(out["code"], "config_unreadable", f"value={value!r}")

    def test_a_non_integer_window_does_not_traceback(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        for value in ("abc", 0, -3, True):
            self.configure(base, retention={"evidence": value})
            rc, _out, err = self.run_cli(
                ["archive-scan", "--expired", "--root", str(base)])
            self.assertEqual(rc, 1, f"evidence={value!r} 的 rc 不是 1")
            self.assertIn("config_unreadable", err, f"evidence={value!r}")
            self.assertNotIn("Traceback", err, f"evidence={value!r} 抛了 traceback")

    def test_an_invalid_window_blocks_the_archive_before_copying(self):
        base = self.root()
        self.configure(base, retention={"evidence": 0})
        plan = workbench_service.archive_scan("issues", root=str(base))
        self.assertTrue(plan["ok"], plan["errors"])
        before = self.tree(base)
        out = workbench_service.archive_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "config_unreadable")
        self.assertEqual(self.tree(base), before, "非法配置下仍复制了文件")
        doc, _problem = workbench_archive_index.load(base)
        self.assertEqual(doc["batches"], [], "非法配置被写进了索引")


class ADeletedBatchStaysDeleted(_Base):
    """QA 7301275750 P1: 已删批次不再出现，也不能被再删一次。"""

    def test_a_deleted_batch_leaves_the_listing(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        self.run_cli(["archive-prune", "--confirm", "--batch", row["archive_id"],
                      "--root", str(base)])
        listed = workbench_service.archive_scan_expired(root=str(base))
        self.assertTrue(listed["ok"], listed["errors"])
        self.assertEqual(listed["evidence"]["count"], 0)
        self.assertEqual(listed["evidence"].get("skipped"), 1)

    def test_a_second_prune_is_refused_and_keeps_the_first_stamp(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        self.run_cli(["archive-prune", "--confirm", "--batch", row["archive_id"],
                      "--root", str(base)])
        doc, _problem = workbench_archive_index.load(base)
        first = next(item for item in doc["batches"]
                     if item["archive_id"] == row["archive_id"])["deleted_at"]
        rc, _out, err = self.run_cli(
            ["archive-prune", "--confirm", "--batch", row["archive_id"],
             "--root", str(base)])
        self.assertEqual(rc, 1)
        self.assertIn("not_expired", err)
        doc, _problem = workbench_archive_index.load(base)
        again = next(item for item in doc["batches"]
                     if item["archive_id"] == row["archive_id"])["deleted_at"]
        self.assertEqual(again, first, "deleted_at 被覆盖了")


class AnUnmeasurableBatchSaysSo(_Base):
    """QA 7301275750 P2: 读不出大小记 unknown，不填 0。"""

    def test_a_missing_manifest_is_reported_not_zeroed(self):
        base = self.root()
        row = self.archived(base)
        self.age(base, row["archive_id"], 60)
        Path(row["manifest"]).unlink()
        doc, _problem = workbench_archive_index.load(base)
        for item in doc["batches"]:
            item.pop("bytes", None)
            item.pop("files", None)
        workbench_archive_index.index_path(base).write_text(
            json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        out = workbench_service.archive_scan_expired(root=str(base))
        self.assertTrue(out["ok"], out["errors"])
        candidate = out["evidence"]["candidates"][0]
        self.assertIsNone(candidate["bytes"], "读不出的大小被填成了 0")
        self.assertIn("size_problem", candidate)
        self.assertEqual(out["evidence"]["bytes"], 0)
        self.assertTrue(any("大小读不出" in line for line in out["warnings"]))


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
