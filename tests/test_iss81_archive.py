"""#81 里程碑 2b-2: ``archive_scan`` / ``archive_apply`` against the裁决.

Why this file exists
--------------------
The裁决 (cid 7247703272) lists seven hard criteria and two constraints, and every
one of them is a behaviour an operator depends on rather than a function that
exists. Each criterion is one class below, driven through ``cli.main([...])``
where a script would drive it — a service-level case cannot see a command that
was never registered, which this project paid for in 里程碑 1, 2a and 2b-1.

Seven criteria, one class each:

1. ``CountsBytesAndHashesReconcile`` -- after an archive, every file's size and
   digest are still what the scan said, and the index agrees with the batch.
2. ``ClaimsBlockTheMove``           -- an active Assignment and a pin each stop
   their file, with a reason; nothing is relocated by force.
3. ``AChangedFileStopsTheApply``    -- a file edited between scan and apply is a
   refusal; no file is copied.
4. ``AFailedArchiveKeepsTheSource`` -- an unwritable target leaves every source
   byte, and still writes no index entry.
5. ``TheIndexHoldsNoContent``       -- ``archive/index.json`` carries references
   only: no field of it contains a file body.
6. ``NothingIsEverDeleted``         -- this milestone contains no delete path at
   all, asserted over the source text.
7. ``ScanWritesNothing``            -- a scan changes no mtime and adds no file.

Two constraints, one class each:

8. ``EscapeReasonHasOneDefinition``  -- the archive reuses the one path rule.
9. ``TheCommandsAreWired``           -- both commands are registered, with the
   documented exit codes and the seven-key shape.

Run: ``python -m pytest tests/test_iss81_archive.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import (
    agent_config,
    cli,
    workbench_archive_apply,
    workbench_archive_guard,
    workbench_archive_index,
    workbench_backup_paths,
    workbench_result,
    workbench_root,
    workbench_service,
)

#: The keys every service answer must carry (2a 硬判据 6, still true here).
SHAPE = set(workbench_result.KEYS)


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
        """A workbench with two handoff records and two recycle artifacts."""
        base = self.tmp / name
        workbench_service.init(str(base))
        (base / "handoff" / "iss1.md").write_text("# ISS-1 记录\n", encoding="utf-8")
        (base / "handoff" / "iss2.md").write_text("# ISS-2 记录\n", encoding="utf-8")
        (base / "trash" / "diag.py").write_text("print('diag')\n", encoding="utf-8")
        (base / "trash" / "out.log").write_text("ok\n", encoding="utf-8")
        return base

    def scan(self, base, kind="issues", **kwargs) -> dict:
        return workbench_service.archive_scan(kind, root=str(base), **kwargs)

    def scan_and_apply(self, base, kind="issues") -> dict:
        plan = self.scan(base, kind)
        self.assertTrue(plan["ok"], plan["errors"])
        return workbench_service.archive_apply(plan)

    def tree(self, base: Path) -> dict:
        """``rel -> (size, sha256)``; the comparison重排 must not change."""
        from super_agent.workbench_archive_scan import sha256_file

        return {p.relative_to(base).as_posix(): (p.stat().st_size, sha256_file(p))
                for p in base.rglob("*") if p.is_file()}

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def assert_shape(self, out):
        self.assertEqual(set(out) - {"plan"}, SHAPE, out)


class CountsBytesAndHashesReconcile(_Base):
    """硬判据 1: 归档前后逐项比对，缺一即失败。"""

    def test_each_archived_file_matches_the_scanned_digest(self):
        base = self.root()
        scanned = self.scan(base)
        self.assertTrue(scanned["ok"], scanned["errors"])
        planned = {row["path"]: row for row in scanned["plan"]["files"]}
        out = workbench_service.archive_apply(scanned)
        self.assertTrue(out["ok"], out["errors"])
        batch = Path(out["evidence"]["batch"])
        self.assertEqual(out["evidence"]["files"], len(planned))
        self.assertEqual(out["evidence"]["bytes"],
                         sum(int(row["bytes"]) for row in planned.values()))
        from super_agent.workbench_archive_scan import sha256_file

        for rel, row in planned.items():
            here = batch / "files" / rel
            self.assertTrue(here.is_file(), f"{rel} 没被归档")
            self.assertEqual(here.stat().st_size, row["bytes"], f"{rel} 字节不符")
            self.assertEqual(sha256_file(here), row["sha256"], f"{rel} hash 不符")

    def test_the_index_entry_agrees_with_the_batch(self):
        base = self.root()
        out = self.scan_and_apply(base)
        doc, problem = workbench_archive_index.load(base)
        self.assertEqual(problem, "")
        self.assertEqual(len(doc["batches"]), 1)
        row = doc["batches"][0]
        self.assertEqual(row["archive_id"], out["evidence"]["archive_id"])
        self.assertEqual(row["files"], out["evidence"]["files"])
        self.assertEqual(row["bytes"], out["evidence"]["bytes"])
        self.assertEqual(row["sha256"], out["evidence"]["sha256"])
        manifest = json.loads(Path(row["manifest"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["counts"]["files"], row["files"])
        self.assertEqual(manifest["counts"]["bytes"], row["bytes"])

    def test_a_second_batch_is_appended_not_replacing_the_first(self):
        base = self.root()
        first = self.scan_and_apply(base)
        second = self.scan_and_apply(base)
        self.assertTrue(second["ok"], second["errors"])
        self.assertNotEqual(first["evidence"]["archive_id"],
                            second["evidence"]["archive_id"])
        doc, _problem = workbench_archive_index.load(base)
        self.assertEqual([row["archive_id"] for row in doc["batches"]],
                         [first["evidence"]["archive_id"],
                          second["evidence"]["archive_id"]])


class ClaimsBlockTheMove(_Base):
    """硬判据 2: 活动 Assignment 与 pin 不被移动。"""

    def _sidecar(self, artifact: Path, **extra) -> None:
        doc = {"schema_version": 1, "artifact_id": "art_test", **extra}
        workbench_archive_guard.sidecar_for(artifact).write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def _bind(self, base: Path, active: bool, aid="asg_81_worker_1") -> None:
        status = "working" if active else "completed"
        index = {"version": 1, "meta": {}, "issues": {},
                 "assignments": {aid: {"id": aid, "status": status,
                                       "issue": 81, "role": "worker"}}}
        (base / "data" / "index.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def test_an_active_assignment_blocks_its_file(self):
        base = self.root()
        self._bind(base, active=True)
        self._sidecar(base / "trash" / "diag.py", assignment_id="asg_81_worker_1")
        out = self.scan(base, "artifacts")
        self.assertTrue(out["ok"], out["errors"])
        paths = [row["path"] for row in out["plan"]["files"]]
        self.assertNotIn("diag.py", paths)
        blocked = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("active_assignment", blocked.get("diag.py", ""))
        self.assertIn("asg_81_worker_1", blocked["diag.py"])
        self.assertIn("out.log", paths, "未被认领的同级文件应照常归档")

    def test_a_finished_assignment_does_not_block(self):
        base = self.root()
        self._bind(base, active=False)
        self._sidecar(base / "trash" / "diag.py", assignment_id="asg_81_worker_1")
        out = self.scan(base, "artifacts")
        self.assertIn("diag.py", [row["path"] for row in out["plan"]["files"]])

    def test_a_pin_blocks_its_file(self):
        base = self.root()
        self._sidecar(base / "trash" / "out.log",
                      retention={"policy": "pinned", "pinned": True})
        out = self.scan(base, "artifacts")
        blocked = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("pinned", blocked.get("out.log", ""))
        self.assertNotIn("out.log", [row["path"] for row in out["plan"]["files"]])

    def test_an_unclaimed_file_is_archived_but_reported(self):
        # §7 lists 未知来源 beside assignments and pins. With no registry to ask,
        # the honest answer is "archive it and say the origin is unknown" rather
        # than refusing every file that predates the sidecar convention.
        base = self.root()
        out = self.scan(base, "artifacts")
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["plan"]["unclaimed"],
                         len(out["plan"]["files"]))
        self.assertTrue(any("未知来源" in line for line in out["warnings"]),
                        out["warnings"])
        claimed = base / "trash" / "out.log"
        self._sidecar(claimed, assignment_id="asg_81_qa_1")
        after = self.scan(base, "artifacts")
        self.assertEqual(after["plan"]["unclaimed"],
                         len(after["plan"]["files"]) - 1)

    def test_an_unreadable_sidecar_refuses_rather_than_assuming_no_claim(self):
        base = self.root()
        workbench_archive_guard.sidecar_for(base / "trash" / "diag.py").write_text(
            "{not json", encoding="utf-8")
        out = self.scan(base, "artifacts")
        blocked = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("sidecar_unreadable", blocked.get("diag.py", ""))


    def test_an_unreadable_index_refuses_the_whole_scan(self):
        base = self.root()
        (base / "data" / "index.json").write_text("{not json", encoding="utf-8")
        out = self.scan(base)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "claims_unreadable")
        self.assertIn("index.json", out["errors"][0])

    def test_a_claimed_file_is_never_copied_even_when_the_plan_is_replayed(self):
        base = self.root()
        plan = self.scan(base, "artifacts")
        self.assertTrue(plan["ok"], plan["errors"])
        # A pin appears between scan and apply: the re-scan sees it, the digest
        # moves, and the apply refuses instead of copying the now-claimed file.
        self._sidecar(base / "trash" / "diag.py",
                      retention={"policy": "pinned", "pinned": True})
        out = workbench_service.archive_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "plan_stale")
        self.assertEqual(list((base / "archive").rglob("files")), [],
                         "被认领的文件仍被复制了")


class TheClaimCarrierFollowsItsArtifact(_Base):
    """QA 7248076194 P0: a sidecar is a claim, not independent evidence.

    Reproduced there: ``live.md`` was refused for the claim inside
    ``live.md.json``, while ``live.md.json`` — the claim itself — was archived
    into the same batch. These three cases are the入口级 ones QA asked for, and
    the third is the one that stops the fix from becoming "refuse every .json".
    """

    def _claim(self, base: Path, artifact: str, **extra) -> None:
        target = base / "handoff" / artifact
        workbench_archive_guard.sidecar_for(target).write_text(
            json.dumps({"schema_version": 1, **extra}, ensure_ascii=False),
            encoding="utf-8")

    def _active(self, base: Path, aid="asg_live_1") -> None:
        (base / "data" / "index.json").write_text(json.dumps({
            "assignments": {aid: {"id": aid, "status": "working", "role": "worker"}},
            "issues": {}}, ensure_ascii=False), encoding="utf-8")

    def test_an_active_assignment_sidecar_is_not_archived_and_names_its_owner(self):
        base = self.root()
        self._active(base)
        self._claim(base, "iss1.md", assignment_id="asg_live_1")
        out = self.scan(base)
        self.assertTrue(out["ok"], out["errors"])
        archived = [row["path"] for row in out["plan"]["files"]]
        self.assertNotIn("iss1.md", archived)
        self.assertNotIn("iss1.md.json", archived, "承载 claim 的 sidecar 被归档了")
        reasons = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("active_assignment", reasons.get("iss1.md", ""))
        self.assertIn("sidecar_of_blocked", reasons.get("iss1.md.json", ""))
        self.assertIn("iss1.md", reasons["iss1.md.json"], "没点名它属于哪个 artifact")

        applied = workbench_service.archive_apply(out)
        self.assertTrue(applied["ok"], applied["errors"])
        manifest = json.loads(
            (Path(applied["evidence"]["batch"]) / "manifest.json").read_text(
                encoding="utf-8"))
        shipped = [row["path"] for row in manifest["files"]]
        self.assertNotIn("iss1.md.json", shipped, "归档包里仍带着活动 claim")
        self.assertIn("iss2.md", shipped, "未被 claim 的同级文件应照常归档")

    def test_a_pinned_sidecar_is_not_archived(self):
        base = self.root()
        self._claim(base, "iss2.md", retention={"policy": "pinned", "pinned": True})
        out = self.scan(base)
        self.assertTrue(out["ok"], out["errors"])
        archived = [row["path"] for row in out["plan"]["files"]]
        self.assertNotIn("iss2.md.json", archived)
        reasons = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("pinned", reasons.get("iss2.md", ""))
        self.assertIn("sidecar_of_blocked", reasons.get("iss2.md.json", ""))

    def test_a_sidecar_of_a_sidecar_follows_the_same_chain(self):
        # One step was not enough: ``x.json.json`` describes the sidecar, and
        # archiving it beside a batch that refused ``x`` is the same
        # contradiction one level deeper (measured before this case existed).
        base = self.root()
        self._active(base)
        self._claim(base, "iss1.md", assignment_id="asg_live_1")
        (base / "handoff" / "iss1.md.json.json").write_text(
            json.dumps({"note": "meta of the sidecar"}), encoding="utf-8")
        out = self.scan(base)
        archived = [row["path"] for row in out["plan"]["files"]]
        self.assertEqual([rel for rel in archived if rel.startswith("iss1.md")], [],
                         "claim 链上仍有文件被归档")
        reasons = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("sidecar_of_blocked", reasons.get("iss1.md.json.json", ""))

    def test_an_orphan_sidecar_carrying_a_live_claim_is_not_archived(self):
        # No artifact to follow, so the chain is silent -- yet the file still
        # says "asg_live_1 is working". Shipping that claim is the same defect
        # QA named, one shape further out.
        base = self.root()
        self._active(base)
        (base / "handoff" / "gone.md.json").write_text(
            json.dumps({"assignment_id": "asg_live_1"}), encoding="utf-8")
        out = self.scan(base)
        archived = [row["path"] for row in out["plan"]["files"]]
        self.assertNotIn("gone.md.json", archived, "孤儿 sidecar 的活 claim 被归档")
        reasons = {row["path"]: row["reason"] for row in out["plan"]["blocked"]}
        self.assertIn("self_claim", reasons.get("gone.md.json", ""))
        self.assertIn("asg_live_1", reasons["gone.md.json"])

    def test_a_sidecar_with_no_claim_still_archives(self):
        # The fix must not degenerate into "refuse every .json": historical
        # evidence would then be unarchivable for ever, which QA called worse
        # than the gap. Two shapes of legitimate sidecar: a finished assignment's
        # and an orphan whose artifact is not in the source at all.
        base = self.root()
        (base / "data" / "index.json").write_text(json.dumps({
            "assignments": {"asg_done_1": {"status": "completed"}},
            "issues": {}}, ensure_ascii=False), encoding="utf-8")
        self._claim(base, "iss1.md", assignment_id="asg_done_1")
        (base / "handoff" / "gone.md.json").write_text(
            json.dumps({"assignment_id": "asg_long_gone"}), encoding="utf-8")
        out = self.scan(base)
        self.assertTrue(out["ok"], out["errors"])
        archived = [row["path"] for row in out["plan"]["files"]]
        self.assertIn("iss1.md.json", archived, "已完成 Assignment 的 sidecar 应可归档")
        self.assertIn("gone.md.json", archived, "孤立 sidecar（artifact 不在）应可归档")
        self.assertEqual(out["plan"]["blocked"], [])

class AChangedFileStopsTheApply(_Base):
    """硬判据 3: 扫描后被改的文件不许移动。"""

    def test_an_edited_file_makes_the_plan_stale(self):
        base = self.root()
        plan = self.scan(base)
        (base / "handoff" / "iss1.md").write_text("# 被改过\n", encoding="utf-8")
        out = workbench_service.archive_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "plan_stale")
        self.assert_shape(out)
        self.assertEqual(list((base / "archive").rglob("files")), [],
                         "计划过期时仍复制了文件")

    def test_a_new_file_makes_the_plan_stale_too(self):
        # A plan that listed one file and now sees two would otherwise archive
        # the second without ever showing it to the operator.
        base = self.root()
        plan = self.scan(base)
        (base / "handoff" / "iss3.md").write_text("# 新增\n", encoding="utf-8")
        out = workbench_service.archive_apply(plan)
        self.assertEqual(out["code"], "plan_stale")

    def test_a_deleted_file_makes_the_plan_stale(self):
        base = self.root()
        plan = self.scan(base)
        (base / "handoff" / "iss2.md").unlink()
        out = workbench_service.archive_apply(plan)
        self.assertEqual(out["code"], "plan_stale")


class AFailedArchiveKeepsTheSource(_Base):
    """硬判据 4: 目标不可写 ⇒ ok:false，源一个字节不动，不许先删后写。"""

    def test_an_unwritable_target_leaves_every_source_byte(self):
        base = self.root()
        before = self.tree(base)
        plan = self.scan(base)
        self.assertTrue(plan["ok"], plan["errors"])
        # The snapshot copies first (that is §7's order), so the injection is
        # aimed past it: only the batch copy fails, which is the case where the
        # target is unwritable after a good snapshot.
        real = workbench_archive_apply.shutil.copyfile
        calls = {"n": 0}
        planned = len(plan["plan"]["files"])

        def boom(source, target):
            calls["n"] += 1
            if calls["n"] > planned:
                raise PermissionError(13, "injected: 拒绝访问")
            return real(source, target)

        with mock.patch.object(workbench_archive_apply.shutil, "copyfile", boom):
            out = workbench_service.archive_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "copy_failed")
        self.assertIn("拒绝访问", out["errors"][0])
        self.assertIn("源文件未改动", out["errors"][0])
        self.assertEqual(self.tree(base), before, "失败后源文件被改动")
        doc, _problem = workbench_archive_index.load(base)
        self.assertEqual(doc["batches"], [], "失败的归档写了索引")

    def test_a_failed_snapshot_stops_before_any_copy(self):
        base = self.root()
        before = self.tree(base)
        plan = self.scan(base)
        with mock.patch.object(workbench_archive_apply.shutil, "copyfile",
                               side_effect=OSError(28, "injected: no space")):
            out = workbench_service.archive_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "snapshot_failed")
        self.assertEqual(self.tree(base), before)

    def test_an_existing_batch_directory_is_not_overwritten(self):
        base = self.root()
        plan = self.scan(base)
        with mock.patch.object(workbench_archive_apply, "_archive_id",
                               return_value="arch-fixed"):
            first = workbench_service.archive_apply(plan)
            self.assertTrue(first["ok"], first["errors"])
            again = workbench_service.archive_apply(plan)
        self.assertFalse(again["ok"])
        self.assertEqual(again["code"], "archive_exists")


class TheIndexHoldsNoContent(_Base):
    """硬判据 5: 索引只存引用，不复制长正文。"""

    def test_no_field_of_the_index_carries_a_file_body(self):
        base = self.root()
        body = "SECRET-BODY-MARKER-7f3a1c"
        (base / "handoff" / "long.md").write_text("# 长正文\n" + body + "\n",
                                                  encoding="utf-8")
        out = self.scan_and_apply(base)
        self.assertTrue(out["ok"], out["errors"])
        raw = workbench_archive_index.index_path(base).read_text(encoding="utf-8")
        self.assertNotIn(body, raw, "索引里出现了文件正文")
        self.assertNotIn("# 长正文", raw)
        doc = json.loads(raw)
        allowed = set(workbench_archive_index.ENTRY_KEYS)
        for row in doc["batches"]:
            self.assertEqual(set(row), allowed, "索引条目出现额外字段")
            # #209 A: the row's size was being measured with the *temp
            # directory's* own path inside ``source``/``target``/``manifest``.
            # A long random temp name pushed an otherwise fine row past the cap
            # (measured 2026-12-06: 644 on a runner, 695 locally), so the case
            # failed on path length rather than on copied content -- the exact
            # confusion this threshold exists to catch. Measure the row as the
            # index would hold it *after* the workbench moved: same count, same
            # concern, no dependence on where the fixture happens to live.
            size = len(json.dumps(self._portable(row, base), ensure_ascii=False))
            self.assertLessEqual(size, 600, f"索引条目过大（{size} 字节），"
                                           "可能复制了正文")

    def _portable(self, row: dict, base) -> dict:
        """``row`` with the fixture root swapped for a fixed-length stand-in."""
        prefix = str(base)
        return {key: (value.replace(prefix, "<root>") if isinstance(value, str)
                      else value)
                for key, value in row.items()}

    def test_the_index_records_retention_without_enforcing_it(self):
        base = self.root()
        self.scan_and_apply(base)
        doc, _problem = workbench_archive_index.load(base)
        retention = doc["batches"][0]["retention"]
        self.assertEqual(retention["policy"], "evidence")
        self.assertEqual(retention["days"], 30)
        # Nothing reads expires_at to delete anything: the record is informational.
        self.assertNotIn("expires_at", retention)


class NothingIsEverDeleted(_Base):
    """硬判据 6: 本轮不许有任何删除路径。"""

    def test_the_writing_modules_hold_no_delete_call(self):
        modules = [workbench_archive_apply, workbench_archive_index]
        spellings = (".unlink(", "rmtree(", "os.remove(", ".rmdir(")
        for module in modules:
            text = Path(module.__file__).read_text(encoding="utf-8")
            for spelling in spellings:
                self.assertNotIn(spelling, text,
                                 f"{Path(module.__file__).name} 含 {spelling}")

    def test_the_source_survives_a_successful_archive(self):
        base = self.root()
        before = self.tree(base)
        out = self.scan_and_apply(base)
        self.assertTrue(out["ok"], out["errors"])
        after = self.tree(base)
        for rel, value in before.items():
            self.assertEqual(after.get(rel), value, f"{rel} 归档后被改动或删除")
        self.assertTrue(out["evidence"]["source_retained"])
        self.assertTrue(any("源文件保留未删" in line for line in out["warnings"]))


class ScanWritesNothing(_Base):
    """硬判据 7: 扫描后目录 mtime 不变、无新文件。"""

    def _stamps(self, base: Path) -> dict:
        return {str(p): p.stat().st_mtime_ns
                for p in sorted(base.rglob("*"))}

    def test_a_scan_changes_no_mtime_and_adds_no_file(self):
        base = self.root()
        before = self._stamps(base)
        out = self.scan(base, "artifacts")
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(self._stamps(base), before, "扫描改动了工作台")

    def test_a_scan_of_an_empty_kind_creates_nothing(self):
        empty = self.tmp / "empty-wb"
        workbench_service.init(str(empty))
        stamps = self._stamps(empty)
        out = self.scan(empty)
        self.assertTrue(out["ok"])
        self.assertEqual(out["code"], "empty")
        self.assertEqual(self._stamps(empty), stamps)

    def test_the_cli_scan_writes_no_plan_unless_asked(self):
        base = self.root()
        rc, out, err = self.run_cli(
            ["archive-scan", "--kind", "artifacts", "--root", str(base), "--json"])
        self.assertEqual(rc, 0, err)
        body = json.loads(out)
        self.assertNotIn("plan_file", body["evidence"])


class EscapeReasonHasOneDefinition(_Base):
    """2b 前置: 路径判定复用一份，不写第三份。"""

    def test_there_is_still_exactly_one_definition_in_the_package(self):
        package = Path(workbench_backup_paths.__file__).parent
        hits = [path for path in package.rglob("*.py")
                if "def escape_reason" in path.read_text(encoding="utf-8")]
        self.assertEqual([path.name for path in hits],
                         [workbench_backup_paths.__file__.rsplit(os.sep, 1)[-1]])

    def test_the_archive_reuses_it_instead_of_redefining_it(self):
        from super_agent import workbench_archive_scan

        text = Path(workbench_archive_scan.__file__).read_text(encoding="utf-8")
        self.assertIn("escape_reason", text)
        self.assertNotIn("def escape_reason", text)


class TheCommandsAreWired(_Base):
    """The pair is registered, and the exit codes are the documented ones."""

    def test_scan_then_apply_through_the_cli(self):
        base = self.root()
        plan_file = self.tmp / "plan.json"
        rc, out, err = self.run_cli([
            "archive-scan", "--kind", "issues", "--root", str(base),
            "--plan-out", str(plan_file)])
        self.assertEqual(rc, 0, err)
        self.assertIn("scan ok", out)
        self.assertTrue(plan_file.is_file())

        rc, out, err = self.run_cli(["archive-apply", "--plan", str(plan_file)])
        self.assertEqual(rc, 0, err)
        self.assertIn("apply ok", out)
        doc, _problem = workbench_archive_index.load(base)
        self.assertEqual(len(doc["batches"]), 1)

    def test_a_missing_plan_file_exits_one(self):
        rc, _out, err = self.run_cli(
            ["archive-apply", "--plan", str(self.tmp / "nope.json")])
        self.assertEqual(rc, 1)
        self.assertIn("计划文件不存在", err)

    def test_an_unresolved_root_exits_two(self):
        rc, _out, err = self.run_cli(["archive-scan", "--kind", "issues", "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("root_missing", err + _out)

    def test_the_json_form_carries_the_service_shape(self):
        base = self.root()
        rc, out, _err = self.run_cli(
            ["archive-scan", "--kind", "issues", "--root", str(base), "--json"])
        self.assertEqual(rc, 0)
        body = json.loads(out)
        self.assertEqual(set(body) - {"plan"}, SHAPE)
        self.assertIn("plan", body)

    def test_a_stale_plan_exits_one_and_names_the_code(self):
        base = self.root()
        plan_file = self.tmp / "plan.json"
        self.run_cli(["archive-scan", "--kind", "issues", "--root", str(base),
                      "--plan-out", str(plan_file)])
        (base / "handoff" / "iss1.md").write_text("# 改了\n", encoding="utf-8")
        rc, _out, err = self.run_cli(["archive-apply", "--plan", str(plan_file)])
        self.assertEqual(rc, 1)
        self.assertIn("plan_stale", err)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
