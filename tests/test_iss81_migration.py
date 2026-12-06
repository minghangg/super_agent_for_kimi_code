"""#81 里程碑 2b-1: ``migration_preview`` / ``migration_apply`` against the裁决.

Why this file exists
--------------------
The裁决 (cid 7247096376) lists six hard criteria and two preconditions QA added
for 2b. Each criterion is one class below, and every one is driven through
``cli.main([...])`` where a script would drive it — a service-level case cannot see
a command that was never registered, which this project already paid for once
(#81 里程碑 1 P1-1) and once more in 2a.

Six criteria, one class each:

1. ``ConflictsAreNeverOverwritten``  -- a differing byte in the target ⇒ refuse,
   list the file, change nothing.
2. ``ATamperedPackageIsRefused``     -- one byte changed ⇒ preview and apply both
   fail, before the target is read.
3. ``NoOldAbsolutePathsSurvive``     -- after a migration to another root, the old
   absolute string is gone from every rewritten document.
4. ``AFailedImportRollsBack``        -- an injected ``OSError`` mid-move ⇒ the
   target is exactly what it was before, and the marker and stage are gone.
5. ``TheSourceIsNeverDeleted``       -- the package and the source root are both
   still readable afterwards, with the same file count.
6. ``AnotherRootStillResolves``      -- the migrated root resolves its own paths
   under itself, which is what "the relative values moved with it" means.

Two preconditions, one class each (QA's, per the裁决):

7. ``EscapeReasonHasOneDefinition``  -- ``escape_reason`` is defined once and the
   migrator calls it instead of writing its own path rule.
8. ``EmptyDirectoriesAreRestored``   -- a restored root gets ``manifest
   .directories`` back, not just the files.

Run: ``python -m pytest tests/test_iss81_migration.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import subproc_text

from super_agent import (
    agent_config,
    cli,
    workbench_backup_paths,
    workbench_migration_apply,
    workbench_migration_stage,
    workbench_result,
    workbench_root,
    workbench_service,
)

#: The keys every service answer must carry (裁决 硬判据 6 in 2a, still true here).
SHAPE = set(workbench_result.KEYS)

#: A source-root path that must not survive a migration, spelled once so a failed
#: assertion prints the string the operator can grep for.
OLD = "D:/old-box/workbench"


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
    def source(self, name="src", *, paths=True) -> Path:
        """A workbench whose private file names absolute paths under itself."""
        root = self.tmp / name
        workbench_service.init(str(root))
        (root / "data" / "index.json").write_text(
            json.dumps({"version": 1, "assignments": {}}), encoding="utf-8")
        if paths:
            doc = {
                "schema_version": 1,
                "paths": {"state_dir": str(root / "data"),
                          "engine_state_dir": str(root / "data")},
                "engine": {"lwa_root": str(root / "lwa")},
                "github": {"projects": {"demo": "owner/repo"}},
            }
            (root / "config" / "agent.json").write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return root

    def package(self, root, out=None) -> Path:
        made = workbench_service.backup_create(
            str(root), out=str(out or (self.tmp / "pkgs")))
        self.assertTrue(made["ok"], made["errors"])
        return Path(made["evidence"]["package"])

    def preview(self, pkg, target, *remaps) -> dict:
        return workbench_service.migration_preview(
            str(pkg), str(target), remaps=list(remaps))

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def snapshot(self, root: Path) -> dict:
        """``rel -> bytes`` for every file, the comparison a rollback must pass."""
        if not root.is_dir():
            return {}
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob("*") if p.is_file()}

    def assert_shape(self, out):
        self.assertEqual(set(out), SHAPE, out)


class ConflictsAreNeverOverwritten(_Base):
    """硬判据 1: a differing byte in the target is a refusal, not a merge."""

    def test_a_different_file_blocks_the_import_and_changes_nothing(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_text(
            json.dumps({"role": "someone-else"}), encoding="utf-8")
        before = self.snapshot(target)
        out = self.preview(pkg, target)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "conflict")
        self.assert_shape(out)
        self.assertEqual([row["path"] for row in out["evidence"]["conflicts"]],
                         ["engine.json"])
        self.assertEqual(self.snapshot(target), before, "目标被改动了")

    def test_apply_refuses_and_writes_nothing(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_text('{"role": "mine"}', encoding="utf-8")
        before = self.snapshot(target)
        refused = self.preview(pkg, target)
        self.assertFalse(refused["ok"])
        # A refused preview hands out no plan, so ``apply`` has nothing to import:
        # the two refusals are one behaviour seen from two sides.
        out = workbench_service.migration_apply(refused)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "plan_required")
        self.assertEqual(self.snapshot(target), before)

    def test_a_file_where_the_package_has_a_directory_is_a_conflict(self):
        # ``handoff`` exists in the target as a *file*: every ``handoff/...`` entry
        # is unwritable, and finding that out during the move is finding out too
        # late (2b 前置 2 reversed — the directory exists in the package).
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "handoff").write_text("not a directory", encoding="utf-8")
        out = self.preview(pkg, target)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "conflict")
        reasons = {row["path"]: row["reason"] for row in out["evidence"]["conflicts"]}
        self.assertIn("文件", reasons.get("handoff"))
        self.assertIn("目录", reasons.get("handoff"))

    def test_a_file_under_a_path_the_package_nests_is_a_conflict_too(self):
        # ``config`` in the package is a directory with ``agent.json`` inside it;
        # in the target it is a file. The top-level check cannot see this one, so
        # it is the parent walk that has to catch it.
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "config").write_text("not a directory", encoding="utf-8")
        out = self.preview(pkg, target)
        self.assertFalse(out["ok"])
        reasons = {row["path"]: row["reason"] for row in out["evidence"]["conflicts"]}
        self.assertEqual(reasons.get("config/agent.json"),
                         "父路径 config 在目标里是文件")


class ATamperedPackageIsRefused(_Base):
    """硬判据 2: one changed byte fails, and it fails inside the package."""

    def _tamper(self, pkg: Path) -> Path:
        victim = pkg / "files" / "config" / "agent.json"
        raw = json.loads(victim.read_text(encoding="utf-8"))
        raw["engine"] = {"lwa_root": "elsewhere"}
        victim.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return victim

    def test_preview_refuses_a_changed_file(self):
        pkg = self.package(self.source())
        self._tamper(pkg)
        target = self.tmp / "dst"
        out = self.preview(pkg, target)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_invalid")
        self.assertTrue(any("agent.json" in line for line in out["errors"]),
                        out["errors"])
        self.assertFalse(target.exists(), "预览在校验失败时碰了目标")

    def test_apply_refuses_the_same_package(self):
        pkg = self.package(self.source())
        plan = self.preview(pkg, self.tmp / "dst")
        self.assertTrue(plan["ok"])
        self._tamper(pkg)
        out = workbench_service.migration_apply(plan)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "plan_stale")
        self.assertFalse((self.tmp / "dst").exists())


class NoOldAbsolutePathsSurvive(_Base):
    """硬判据 3: the old machine's paths are gone from the new root's config."""

    def test_absolute_values_under_the_source_become_relative(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        out = workbench_service.migration_apply(self.preview(pkg, target))
        self.assertTrue(out["ok"], out["errors"])
        doc = json.loads((target / "config" / "agent.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["paths"]["state_dir"], "data")
        self.assertEqual(doc["paths"]["engine_state_dir"], "data")
        self.assertEqual(doc["engine"]["lwa_root"], "lwa")
        self.assertNotIn(str(self.tmp / "src").replace("\\", "/"),
                         json.dumps(doc))

    def test_an_absolute_path_outside_the_source_blocks_until_remapped(self):
        root = self.source()
        doc = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
        doc["engine"]["lwa_root"] = OLD
        (root / "config" / "agent.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        pkg = self.package(root)
        target = self.tmp / "dst"
        blocked = self.preview(pkg, target)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "blocked")
        self.assertEqual([row["key"] for row in blocked["evidence"]["unresolved"]],
                         ["engine.lwa_root"])
        self.assertFalse(target.exists(), "被拒绝的预览碰了目标")

        moved = self.tmp / "new-lwa"
        out = workbench_service.migration_apply(
            self.preview(pkg, target, f"{OLD}={moved}"))
        self.assertTrue(out["ok"], out["errors"])
        doc = json.loads((target / "config" / "agent.json").read_text(encoding="utf-8"))
        # ``new-lwa`` is outside the target, so the value stays absolute at the new
        # place: honest, and it carries no old-machine path.
        self.assertEqual(doc["engine"]["lwa_root"], str(moved).replace("\\", "/"))
        self.assertNotIn(OLD, json.dumps(doc))

    def test_a_malformed_remap_is_refused_not_ignored(self):
        pkg = self.package(self.source())
        out = workbench_service.migration_preview(
            str(pkg), str(self.tmp / "dst"), remaps=[OLD])
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "bad_remap")
        self.assertIn("OLD=NEW", out["errors"][0])


class AFailedImportRollsBack(_Base):
    """硬判据 4: an injected failure leaves the target exactly as it was."""

    def _inject(self, plan, *, after: int) -> dict:
        real = workbench_migration_apply.shutil.move
        calls = {"n": 0}

        def boom(source, target):
            calls["n"] += 1
            if calls["n"] == after:
                raise OSError(28, "injected: no space left on device")
            return real(source, target)

        with mock.patch.object(workbench_migration_apply.shutil, "move", boom):
            return workbench_service.migration_apply(plan)

    def test_a_failure_mid_move_restores_the_previous_state(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        out = self._inject(self.preview(pkg, target), after=3)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "import_failed")
        self.assert_shape(out)
        self.assertIn("no space left", out["errors"][0])
        self.assertTrue(out["evidence"]["rolled_back"])
        self.assertFalse(target.exists(), "回滚后目标根还在")
        self.assertEqual(list(self.tmp.glob(".stage-*")), [], "暂存区没删")

    def test_a_failure_over_a_populated_target_keeps_its_bytes(self):
        root = self.source()
        pkg = self.package(root)
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_bytes((pkg / "files" / "engine.json").read_bytes())
        before = self.snapshot(target)
        out = self._inject(self.preview(pkg, target), after=1)
        self.assertFalse(out["ok"])
        self.assertEqual(self.snapshot(target), before, "回滚删了目标原有的文件")

    def test_the_marker_does_not_survive_a_rollback(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        out = self._inject(self.preview(pkg, target), after=2)
        self.assertFalse(out["ok"])
        self.assertFalse((target / "data" / ".migrating").exists(),
                         "回滚后 .migrating 还在，引擎会拒绝启动")

    def test_a_retry_after_a_rollback_succeeds(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        self._inject(self.preview(pkg, target), after=3)
        out = workbench_service.migration_apply(self.preview(pkg, target))
        self.assertTrue(out["ok"], out["errors"])
        self.assertTrue((target / "config" / "agent.json").is_file())


class TheSourceIsNeverDeleted(_Base):
    """硬判据 5: the package and the source both survive, unchanged."""

    def test_the_package_and_the_source_still_hold_their_files(self):
        root = self.source()
        pkg = self.package(root)
        source_files = sorted(p.relative_to(root).as_posix()
                              for p in root.rglob("*") if p.is_file())
        package_files = sorted(p.relative_to(pkg).as_posix()
                               for p in pkg.rglob("*") if p.is_file())
        out = workbench_service.migration_apply(self.preview(pkg, self.tmp / "dst"))
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(sorted(p.relative_to(root).as_posix()
                                for p in root.rglob("*") if p.is_file()),
                         source_files, "源根被改动或删除")
        self.assertEqual(sorted(p.relative_to(pkg).as_posix()
                                for p in pkg.rglob("*") if p.is_file()),
                         package_files, "包被改动或删除")

    def test_the_pre_import_backup_lives_outside_the_target(self):
        # A snapshot inside the root would be a new directory that was not there
        # before, so "restored to its previous state" would be an approximation.
        # The source's own config names absolute paths, so the migrated document
        # differs from the package's copy and the target must hold the package's
        # bytes for this to be a clean import.
        root = self.source("src2")
        pkg = self.package(root, out=self.tmp / "pkgs2")
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_bytes(
            (pkg / "files" / "engine.json").read_bytes())
        (target / "allowlist.json").write_bytes(
            (pkg / "files" / "allowlist.json").read_bytes())
        (target / "data").mkdir()
        out = workbench_service.migration_apply(self.preview(pkg, target))
        self.assertTrue(out["ok"], out["errors"])
        backup = Path(out["evidence"]["backup"])
        self.assertTrue(backup.is_dir(), out["evidence"])
        self.assertNotIn(target, backup.parents, "备份落在了目标根里面")


class AnotherRootStillResolves(_Base):
    """硬判据 6: after a move, the root resolves its own paths under itself."""

    def test_the_migrated_root_reports_paths_under_itself(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        out = workbench_service.migration_apply(self.preview(pkg, target))
        self.assertTrue(out["ok"], out["errors"])
        seen = workbench_service.inspect(str(target))
        self.assertTrue(seen["ok"], seen["errors"])
        ev = seen["evidence"]
        self.assertEqual(ev["root"], str(target.resolve()))
        self.assertEqual(ev["config_path"],
                         str((target / "config" / "agent.json").resolve()))
        self.assertEqual(ev["redacted"]["state_dir"], "data")

    def test_the_relative_value_follows_a_second_move(self):
        # The point of a relative value: move the migrated root again and its
        # state_dir is still *inside* it, not pointing back at the first target.
        pkg = self.package(self.source())
        first = self.tmp / "first"
        self.assertTrue(workbench_service.migration_apply(
            self.preview(pkg, first))["ok"])
        second = self.tmp / "second"
        import shutil

        shutil.copytree(first, second)
        seen = workbench_service.inspect(str(second))
        self.assertEqual(seen["evidence"]["redacted"]["state_dir"], "data")

    def test_doctor_passes_and_matches_a_plainly_installed_root(self):
        """§6 criterion 6: ``doctor`` passes, and the root behaves like a fresh one.

        Compared against an ``init`` root rather than asserted "all OK": a fresh
        workbench legitimately fails checks that need an engine (bus, cursor), and
        a test that hard-coded "rc=0 everywhere" would encode this laptop's state
        instead of the migration's. What must hold is that a migrated root raises
        **no check a fresh one does not** — that is what "the relative values moved
        with it" means.
        """
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        self.assertTrue(workbench_service.migration_apply(
            self.preview(pkg, target))["ok"])
        plain = self.tmp / "plain"
        self.assertTrue(workbench_service.init(str(plain))["ok"])
        migrated = self._doctor(target)
        fresh = self._doctor(plain)
        self.assertEqual(migrated[0], fresh[0], migrated[2])
        self.assertEqual(migrated[1], fresh[1], "迁移根多出或少掉了检查项")
        self.assertIn(f"workbench root={target.resolve()}", migrated[2])

    def _doctor(self, root: Path):
        """``(rc, check names, lines)`` from a real ``doctor`` subprocess."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("SAFKC_AGENT_CONFIG", "SESS_EVENTS_STATE_DIR")}
        env[workbench_root.WORKBENCH_ENV] = str(root)
        # #209 r3 class 2: `doctor` reads `bus.port` (default 58800) and adds a
        # `bus-down` check that fails when nothing answers. This case compares a
        # migrated root against a freshly initialised one, so both must see the
        # *same* bus answer; otherwise the runner's missing bus turns a
        # path-rewrite assertion into an environment assertion. Name a dead bus
        # via a config file the child reads.
        cfg = Path(env.get("TMPDIR") or tempfile.gettempdir()) / "iss81_dead_bus.json"
        cfg.write_text(json.dumps({"bus": subproc_text.DEAD_BUS}),
                       encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-m", "super_agent.cli", "--config", str(cfg),
             "doctor"],
            # ``check=False``: the exit code is the measurement, not a precondition.
            check=False, capture_output=True, **subproc_text.TEXT, env=env,
            cwd=str(Path(cli.__file__).resolve().parents[1]))
        lines = [line for line in done.stdout.splitlines()
                 if line.startswith(("[OK  ]", "[FAIL]", "[WARN]", "result:"))]
        names = [line.split("] ", 1)[-1].split("  ")[0] for line in lines]
        return done.returncode, names, done.stdout


class EscapeReasonHasOneDefinition(_Base):
    """2b 前置 1: the migrator reuses ``escape_reason`` instead of growing a copy."""

    def test_there_is_exactly_one_definition_in_the_package(self):
        package = Path(workbench_backup_paths.__file__).parent
        hits = [path for path in package.rglob("*.py")
                if "def escape_reason" in path.read_text(encoding="utf-8")]
        self.assertEqual([path.name for path in hits],
                         [workbench_backup_paths.__file__.rsplit(os.sep, 1)[-1]])

    def test_the_writing_half_reuses_it(self):
        """Whichever module writes the payload must import it, not redefine it.

        Asserted over the three modules of the writing path rather than on one
        file: the split between ``apply`` and ``stage`` is an implementation
        detail, and pinning the import to a particular one turns a refactor into a
        test failure without saying anything about the rule.
        """
        writers = [workbench_migration_apply, workbench_migration_stage]
        texts = [Path(module.__file__).read_text(encoding="utf-8")
                 for module in writers]
        self.assertTrue(any("escape_reason" in text for text in texts),
                        "写路径没有复用 escape_reason")
        for text in texts:
            self.assertNotIn("def escape_reason", text)


class EmptyDirectoriesAreRestored(_Base):
    """2b 前置 2: ``manifest.directories`` materialises, not only the files."""

    def test_an_empty_directory_in_the_source_appears_in_the_target(self):
        root = self.source()
        pkg = self.package(root)
        target = self.tmp / "dst"
        out = workbench_service.migration_apply(self.preview(pkg, target))
        self.assertTrue(out["ok"], out["errors"])
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["directories"], "这份包没有空目录，用例失去意义")
        for rel in manifest["directories"]:
            self.assertTrue((target / rel).is_dir(), f"{rel} 没被重建")


class TheCommandsAreWired(_Base):
    """The pair is registered, and the exit codes are the documented ones."""

    def test_preview_then_apply_through_the_cli(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        plan_file = self.tmp / "plan.json"
        rc, out, err = self.run_cli([
            "migration-preview", "--package", str(pkg), "--target", str(target),
            "--plan-out", str(plan_file)])
        self.assertEqual(rc, 0, err)
        self.assertIn("preview ok", out)
        self.assertTrue(plan_file.is_file())

        rc, out, err = self.run_cli(["migration-apply", "--plan", str(plan_file)])
        self.assertEqual(rc, 0, err)
        self.assertIn("apply ok", out)
        self.assertTrue((target / "config" / "agent.json").is_file())

    def test_a_conflict_exits_one_and_names_the_file(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_text("{}", encoding="utf-8")
        rc, _out, err = self.run_cli([
            "migration-preview", "--package", str(pkg), "--target", str(target)])
        self.assertEqual(rc, 1)
        self.assertIn("engine.json", err)

    def test_a_missing_plan_file_exits_one(self):
        rc, _out, err = self.run_cli(
            ["migration-apply", "--plan", str(self.tmp / "nope.json")])
        self.assertEqual(rc, 1)
        self.assertIn("计划文件不存在", err)

    def test_the_json_form_carries_the_service_shape(self):
        pkg = self.package(self.source())
        rc, out, _err = self.run_cli([
            "migration-preview", "--package", str(pkg),
            "--target", str(self.tmp / "dst"), "--json"])
        self.assertEqual(rc, 0)
        body = json.loads(out)
        # ``plan`` is the one addition on success: it is what ``apply`` is handed,
        # and it is not part of the seven-key shape (a refusal has no plan at all).
        self.assertEqual(set(body) - {"plan"}, SHAPE)
        self.assertIn("plan", body)

    def test_a_refusal_has_the_shape_and_no_plan(self):
        pkg = self.package(self.source())
        target = self.tmp / "dst"
        target.mkdir()
        (target / "engine.json").write_text("{}", encoding="utf-8")
        rc, out, _err = self.run_cli([
            "migration-preview", "--package", str(pkg),
            "--target", str(target), "--json"])
        self.assertEqual(rc, 1)
        body = json.loads(out)
        self.assertEqual(set(body), SHAPE)
        self.assertFalse(body["ok"])


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
