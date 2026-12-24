"""P2-3: ``export`` and ``restore`` as one command each way.

Why this file exists
--------------------
The command's value is its **order**, and an order is only as good as its
refusals. Each class below pins one of them: a bad package, a conflict and an
unbound ``cwd`` must be refused with the target's bytes untouched; ``--dry-run``
must write nothing; ``--yes`` must not skip the preview; a live engine must be
refused; and a failure after the backup must leave the target as it was.

The fixture is a real P2-1 package written by :func:`super_agent.migration.export`
-- the writer this command calls -- so restore is tested against the bytes it
will actually receive.

Run: ``python -m pytest tests/test_migration.py -q``
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from super_agent import (deployment_manifest, deployment_preview,
                         migration, pidlock)

ROOT = Path(__file__).resolve().parent.parent


def _write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _snapshot(root: Path) -> dict:
    """``rel -> bytes`` for everything under ``root``: "did the target change"."""
    if not root.is_dir():
        return {}
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


class _Base(unittest.TestCase):
    """A source workbench, its package, and an empty target."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.box = Path(self._tmp.name)
        self.src = self.box / "src"
        self.out = self.box / "out"
        self.dest = self.box / "dest"
        self._build_source()

    def tearDown(self):
        self._tmp.cleanup()

    def _build_source(self):
        _write(self.src / "config" / "agent.json", {
            "schema_version": 3,
            "engine": {"workbench_root": str(self.src)},
            "paths": {"sessions_dir": str(self.box / "sessions")},
            "github": {"projects": {"alpha": "owner/alpha"}},
        })
        _write(self.src / "engine.json", {"workbench_ui": {"port": 58999}})
        _write(self.src / "allowlist.json", {
            "schema_version": 1,
            "projects": {"alpha": {"repo": "owner/alpha",
                                   "cwd": str(self.box / "work" / "alpha")}},
        })
        _write(self.src / "projects" / "alpha" / "runtime" / "index.json",
               {"schema_version": 1})

    def package(self, **kwargs) -> Path:
        out = migration.export(self.src, out=self.out, **kwargs)
        self.assertTrue(out["ok"], out["errors"])
        return Path(out["evidence"]["package"])

    def restore(self, package=None, target=None, **kwargs) -> dict:
        kwargs.setdefault("yes", True)
        kwargs.setdefault("remaps", {"alpha.cwd": str(self.box / "work" / "alpha")})
        kwargs.setdefault("session_root", str(self.box / "sessions"))
        return migration.restore(package or self.package(),
                                 target or self.dest, **kwargs)

    def run_cli(self, *args, timeout: int = 180):
        """``(returncode, stdout, stderr)`` from the real module entry point."""
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        return subprocess.run(
            [sys.executable, "-m", "super_agent.migration", *args],
            capture_output=True, text=True, env=env, cwd=str(ROOT),
            timeout=timeout)

    def _replace_doc(self, package: Path, rel: str, doc) -> None:
        """Write ``doc`` into the package and re-hash it in the manifest."""
        path = package / rel
        _write(path, doc)
        manifest = deployment_manifest.read(package)
        manifest["files"] = [r for r in manifest["files"] if r["path"] != rel]
        manifest["files"].append({"path": rel, "bytes": path.stat().st_size,
                                  "sha256": deployment_manifest.digest_of(path)})
        deployment_manifest.write(package, manifest)


class Export(_Base):
    """One package of a root, written by P2-1's exporter."""

    def test_export_writes_a_package_that_verifies(self):
        out = migration.export(self.src, out=self.out)
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["code"], "full")
        verdict = deployment_manifest.verify(Path(out["evidence"]["package"]))
        self.assertTrue(verdict["ok"], verdict["problems"])

    def test_export_of_a_missing_root_is_refused(self):
        out = migration.export(self.box / "nope", out=self.out)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "root_missing")

    def test_export_passes_the_requested_window_into_the_manifest(self):
        package = self.package(history_days=3, artifact_days=2)
        window = deployment_manifest.read(package)["retention"]
        self.assertEqual(window["history_days"], 3)
        self.assertEqual(window["artifact_days"], 2)

    def test_export_refuses_config_only_with_the_reason(self):
        out = migration.export(self.src, out=self.out, mode="config_only")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "bad_mode")
        self.assertIn("backup", " ".join(out["errors"]))

    def test_export_refuses_a_negative_window(self):
        out = migration.export(self.src, out=self.out, history_days=-1)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "bad_window")

    def test_export_reports_auth_without_its_body(self):
        secret = "ghp_" + "E" * 24
        auth = self.src / "auth" / "projects" / "alpha.env"
        auth.parent.mkdir(parents=True)
        auth.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        out = migration.export(self.src, out=self.out, include_auth=True)
        self.assertTrue(out["ok"], out["errors"])
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn(secret, text)
        self.assertTrue(out["evidence"]["contains_credentials"])


class RestoreMainPath(_Base):
    """The ordered import: bound values, marker cleared, start command printed."""

    def test_restore_writes_the_bound_documents_and_reports_success(self):
        out = self.restore()
        self.assertTrue(out["ok"], out["errors"])
        doc = json.loads((self.dest / "config" / "agent.json")
                         .read_text(encoding="utf-8"))
        # The value on disk is the target's absolute path, not a protocol token:
        # a restored deployment reads a directory it can open.
        self.assertEqual(doc["engine"]["workbench_root"], str(self.dest))
        self.assertEqual(doc["paths"]["sessions_dir"], str(self.box / "sessions"))
        allow = json.loads((self.dest / "allowlist.json").read_text(encoding="utf-8"))
        self.assertEqual(allow["projects"]["alpha"]["cwd"],
                         str(self.box / "work" / "alpha"))
        self.assertNotIn("://", json.dumps(allow))
        self.assertEqual(out["evidence"]["mode"], "v3")

    def test_the_restored_spec_points_into_the_target(self):
        """A declared rules layer lands under the target, cwd at the remap."""
        rules = self.src / "rules-alpha"
        _write(rules / "worker.md", {"x": 1})
        _write(self.src / "allowlist.json", {
            "schema_version": 1,
            "projects": {"alpha": {"repo": "owner/alpha",
                                   "cwd": str(self.box / "work" / "alpha"),
                                   "rules_root": str(rules)}},
        })
        out = self.restore()
        self.assertTrue(out["ok"], out["errors"])
        spec = json.loads((self.dest / "projects" / "alpha" / "spec.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(spec["cwd"], str(self.box / "work" / "alpha"))
        self.assertEqual(spec["rules_root"],
                         str(self.dest / "projects" / "alpha" / "rules"))
        self.assertNotIn(str(self.src), json.dumps(spec))

    def test_the_restored_documents_carry_no_old_path_and_no_protocol(self):
        self.restore()
        for rel in ("config/agent.json", "allowlist.json",
                    "projects/alpha/spec.json"):
            text = (self.dest / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.assertNotIn("://", text)
                self.assertNotIn(str(self.src).replace("\\", "\\\\"), text)

    def test_the_runtime_member_lands_at_its_target_path(self):
        self.restore()
        self.assertTrue((self.dest / "projects" / "alpha" / "runtime"
                         / "index.json").is_file())
        self.assertFalse((self.dest / "control").exists())

    def test_the_marker_is_cleared_and_no_stage_directory_survives(self):
        self.restore()
        self.assertFalse((self.dest / "data" / ".migrating").exists())
        leftovers = [p for p in self.dest.parent.iterdir()
                     if p.name.startswith(migration.STAGE_PREFIX)]
        self.assertEqual(leftovers, [])

    def test_the_start_command_is_printed_not_run(self):
        out = self.restore()
        command = out["evidence"]["start_command"]
        self.assertIn("run", command)
        self.assertIn(str(self.dest), command)
        self.assertIn("-m super_agent.launcher", command)
        self.assertNotIn("super_agent --root", command)
        spec = out["evidence"]["start_spec"]
        self.assertEqual(spec["argv"][1:4], ["-m", "super_agent.launcher", "--config"])
        self.assertIn("-m super_agent.launcher", command)
        self.assertEqual(spec["env"]["SAFKC_WORKBENCH"], str(self.dest))
        # Nothing started it: there is no engine pid under the new root.
        self.assertFalse((self.dest / "data" / "engine.pid").exists())

    def test_the_source_and_package_are_not_deleted(self):
        package = self.package()
        before = _snapshot(self.src)
        self.restore(package)
        self.assertEqual(_snapshot(self.src), before)
        self.assertTrue(package.is_dir())

    def test_the_window_is_reported(self):
        package = self.package(history_days=30, artifact_days=7)
        out = self.restore(package)
        self.assertEqual(out["evidence"]["retention"]["history_days"], 30)
        self.assertEqual(out["evidence"]["retention"]["artifact_days"], 7)

    def test_a_non_empty_identical_target_is_skipped_not_replaced(self):
        self.restore()
        first = _snapshot(self.dest)
        again = self.restore()
        self.assertTrue(again["ok"], again["errors"])
        self.assertEqual(again["evidence"]["moved"], 0)
        self.assertTrue(again["evidence"]["skipped"])
        self.assertEqual(_snapshot(self.dest), first)


class RemapsAndSessionRoot(_Base):
    """``--remap`` and ``--session-root`` reach the preview **and** the write."""

    def test_a_remapped_cwd_is_written_as_the_operator_named_it(self):
        package = self.package()
        new = self.box / "moved" / "alpha"
        out = self.restore(package, remaps={"alpha.cwd": str(new)})
        self.assertTrue(out["ok"], out["errors"])
        allow = json.loads((self.dest / "allowlist.json").read_text(encoding="utf-8"))
        self.assertEqual(allow["projects"]["alpha"]["cwd"], str(new))
        # One audit row for one value: not "bound, then replaced".
        rows = [r for r in out["evidence"]["config_changes"]
                if r["key"] == "projects.alpha.cwd"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rule"], "override")

    def test_a_session_root_override_is_written(self):
        package = self.package()
        new = self.box / "newsessions"
        out = self.restore(package, session_root=str(new))
        self.assertTrue(out["ok"], out["errors"])
        doc = json.loads((self.dest / "config" / "agent.json")
                         .read_text(encoding="utf-8"))
        self.assertEqual(doc["paths"]["sessions_dir"], str(new))

    def test_dry_run_uses_the_same_bindings_as_the_write(self):
        package = self.package()
        remaps = {"alpha.cwd": str(self.box / "moved" / "alpha")}
        dry = migration.restore(package, self.dest, dry_run=True, remaps=remaps,
                                session_root=str(self.box / "sessions"))
        self.assertTrue(dry["ok"], dry["errors"])
        self.assertFalse(self.dest.exists())
        dry_rows = {(r["key"], r["after"]) for r in dry["evidence"]["config_changes"]}
        written = migration.restore(package, self.dest, yes=True, remaps=remaps,
                                    session_root=str(self.box / "sessions"))
        self.assertTrue(written["ok"], written["errors"])
        write_rows = {(r["key"], r["after"])
                      for r in written["evidence"]["config_changes"]}
        self.assertEqual(dry_rows, write_rows)

    def test_a_malformed_remap_is_refused_before_anything_runs(self):
        remaps, problem = migration.parse_remaps(["alpha.cwd"])
        self.assertEqual(remaps, {})
        self.assertTrue(problem)

    def test_a_remap_key_without_a_dotted_field_is_refused(self):
        remaps, problem = migration.parse_remaps(["alpha=D:/x"])
        self.assertEqual(remaps, {})
        self.assertTrue(problem)


class BackupContainsTheOldTarget(_Base):
    """The pre-write backup really holds the target's old bytes."""

    def test_the_backup_package_contains_a_file_that_was_already_there(self):
        package = self.package()
        self.dest.mkdir()
        old = self.dest / "handoff" / "old.md"
        old.parent.mkdir(parents=True)
        old.write_text("OLD-HANDOFF-BYTES\n", encoding="utf-8")
        out = self.restore(package)
        self.assertTrue(out["ok"], out["errors"])
        backup = Path(out["evidence"]["backup"])
        self.assertTrue(backup.is_dir(), out["evidence"])
        saved = backup / "files" / "handoff" / "old.md"
        self.assertTrue(saved.is_file(), sorted(
            p.relative_to(backup).as_posix() for p in backup.rglob("*")))
        self.assertEqual(saved.read_text(encoding="utf-8"), "OLD-HANDOFF-BYTES\n")


class DryRunAndConfirmation(_Base):
    """``--dry-run`` writes nothing; ``--yes`` never replaces the preview."""

    def test_dry_run_reports_the_preview_and_writes_nothing(self):
        out = self.restore(dry_run=True)
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["code"], "dry_run")
        self.assertFalse(self.dest.exists())
        self.assertTrue(out["evidence"]["config_changes"])

    def test_dry_run_still_shows_a_conflict_rather_than_writing(self):
        package = self.package()
        self.dest.mkdir()
        (self.dest / "engine.json").write_text('{"mine": true}\n', encoding="utf-8")
        out = migration.restore(package, self.dest, dry_run=True)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "preview_refused")
        self.assertEqual((self.dest / "engine.json").read_text(encoding="utf-8"),
                         '{"mine": true}\n')

    def test_without_yes_the_write_is_refused_after_the_preview(self):
        out = migration.restore(self.package(), self.dest,
                                remaps={"alpha.cwd": str(self.box / "work" / "alpha")},
                                session_root=str(self.box / "sessions"))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "confirmation_required")
        self.assertFalse(self.dest.exists())
        # The preview ran: its findings are in the refusal's evidence.
        self.assertTrue(out["evidence"]["config_changes"])


class RefusalsLeaveTheTargetUntouched(_Base):
    """A bad package, a conflict, an unbound path: the target's bytes do not move."""

    def test_a_tampered_package_is_refused(self):
        package = self.package()
        (package / "control" / "engine.json").write_text('{"x": 1}\n',
                                                         encoding="utf-8")
        out = self.restore(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "preview_refused")
        self.assertFalse(self.dest.exists())

    def test_a_conflicting_file_is_refused_and_kept(self):
        package = self.package()
        self.dest.mkdir()
        here = self.dest / "engine.json"
        here.write_text('{"mine": true}\n', encoding="utf-8")
        before = _snapshot(self.dest)
        out = self.restore(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "preview_refused")
        self.assertEqual(out["evidence"]["conflicts"][0]["reason"], "同名不同内容")
        self.assertEqual(_snapshot(self.dest), before)

    def test_an_unbound_runtime_root_refuses_the_whole_order(self):
        package = self.package()
        self._replace_doc(package, "control/config/agent.json", {
            "schema_version": 3,
            "engine": {"workbench_root": str(self.src),
                       "runtime_root": "/elsewhere/runtime"},
        })
        self.dest.mkdir()
        before = _snapshot(self.dest)
        out = self.restore(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "preview_refused")
        self.assertTrue(any(row["binding_required"]
                            for row in out["evidence"]["unresolved"]))
        self.assertEqual(_snapshot(self.dest), before)

    def test_a_live_engine_on_the_target_is_refused(self):
        package = self.package()
        self.dest.mkdir()
        lock = pidlock.PidLock(self.dest / "data" / "engine.pid")
        lock.path.parent.mkdir(parents=True, exist_ok=True)
        acquired, info = lock.try_acquire()
        self.assertTrue(acquired, info)
        try:
            out = self.restore(package)
        finally:
            lock.release()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "engine_live")
        self.assertEqual(_snapshot(self.dest), {})

    def test_the_refusal_never_prints_the_auth_body(self):
        secret = "ghp_" + "F" * 24
        auth = self.src / "auth" / "projects" / "alpha.env"
        auth.parent.mkdir(parents=True)
        auth.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        package = self.package(include_auth=True)
        self.dest.mkdir()
        (self.dest / "engine.json").write_text('{"mine": true}\n', encoding="utf-8")
        out = self.restore(package)
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn(secret, text)
        self.assertNotIn("GITHUB_TOKEN", text)

    def test_a_package_with_a_binary_auth_payload_still_serialises(self):
        """The regression: a preview carrying the payload's bytes raised TypeError.

        ``json.dumps`` of any result must succeed -- an operator prints it, and
        the CLI's ``--json`` serialises it -- so the payload's bytes may never be
        part of one. Only the count and the boolean are reported.
        """
        auth = self.src / "auth" / "keys" / "id_ed25519"
        auth.parent.mkdir(parents=True)
        auth.write_bytes(bytes(range(256)))
        package = self.package(include_auth=True)
        preview = deployment_preview.preview(package, self.dest)
        text = json.dumps(preview, ensure_ascii=False, default=str)
        self.assertNotIn("plan_bytes", preview)
        self.assertIn('"auth_files": 1', text)
        out = self.restore(package)
        self.assertTrue(out["ok"], out["errors"])
        json.dumps(out, ensure_ascii=False, default=str)
        self.assertEqual(out["evidence"]["auth_files"], 1)


class FailureRollsBack(_Base):
    """A failure after the backup deletes exactly what this run created."""

    def test_a_move_failure_removes_what_was_created(self):
        package = self.package()
        self.dest.mkdir()
        (self.dest / "mine.txt").write_text("keep me\n", encoding="utf-8")
        before = _snapshot(self.dest)

        def boom(stage, dest, created):
            raise OSError("simulated disk failure")

        original = migration.commit.move_in
        migration.commit.move_in = boom
        try:
            out = self.restore(package)
        finally:
            migration.commit.move_in = original
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "import_failed")
        self.assertTrue(out["evidence"]["rolled_back"])
        self.assertEqual(_snapshot(self.dest), before)

    def test_a_stage_failure_never_touches_the_target(self):
        package = self.package()
        self.dest.mkdir()
        before = _snapshot(self.dest)
        original = migration._reconcile

        def boom(stage, manifest, plan):
            raise ValueError("simulated reconcile mismatch")

        migration._reconcile = boom
        try:
            out = self.restore(package)
        finally:
            migration._reconcile = original
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "stage_failed")
        self.assertEqual(_snapshot(self.dest), before)


class Renderer(unittest.TestCase):
    """The printed answer names the window and the start command, and no token."""

    def test_render_restored_shows_window_changes_and_the_start_command(self):
        import contextlib
        import io

        out = {"ok": True, "code": "ok", "operation": "migration_restore",
               "evidence": {"package": "p", "target": "t", "mode": "v3",
                            "files": 3, "moved": 3, "identical_count": 0,
                            "retention": {"history_days": 30, "artifact_days": 7,
                                          "measured_at": "now"},
                            "config_changes": [{"file": "config/agent.json",
                                                "key": "engine.workbench_root",
                                                "before": "D:/old",
                                                "after": "root://"}],
                            "backup": "b", "start_command": "super_agent run"},
               "errors": [], "warnings": []}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = migration.render(out)
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("history=30d", text)
        self.assertIn("artifacts=7d", text)
        self.assertIn("root://", text)
        self.assertIn("未执行", text)

    def test_render_of_a_refusal_returns_one_and_names_the_conflict(self):
        import contextlib
        import io

        out = {"ok": False, "code": "preview_refused",
               "operation": "migration_restore",
               "evidence": {"conflicts": [{"path": "engine.json",
                                           "reason": "同名不同内容"}]},
               "errors": ["conflict"], "warnings": []}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = migration.render(out)
        self.assertEqual(code, 1)
        self.assertIn("同名不同内容", err.getvalue())


class RealCommandLine(_Base):
    """The command as an operator runs it: a subprocess, not a function call.

    ``python -m super_agent.migration`` is the contract the task card names, so
    it is exercised as a subprocess: a help that prints nothing, an exit code
    that is always zero, or a window that never reaches the manifest would all
    pass a function-level test.
    """

    def test_export_help_prints_the_window_and_mode_flags(self):
        done = self.run_cli("export", "--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        for flag in ("--history-days", "--artifact-days", "--mode", "--out"):
            self.assertIn(flag, done.stdout)

    def test_restore_help_prints_the_remap_and_session_root_flags(self):
        done = self.run_cli("restore", "--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        for flag in ("--remap", "--session-root", "--dry-run", "--yes"):
            self.assertIn(flag, done.stdout)

    def test_a_bare_invocation_exits_two_instead_of_doing_nothing(self):
        """No subcommand must not be a silent success (the bug this fixed)."""
        done = self.run_cli()
        self.assertEqual(done.returncode, 2)
        self.assertTrue((done.stdout + done.stderr).strip())

    def test_the_exported_manifest_records_the_window_asked_for(self):
        done = self.run_cli(
            "export", "--root", str(self.src), "--out", str(self.out),
            "--mode", "full", "--history-days", "3", "--artifact-days", "2",
            "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        package = Path(json.loads(done.stdout)["evidence"]["package"])
        window = deployment_manifest.read(package)["retention"]
        self.assertEqual(window["history_days"], 3)
        self.assertEqual(window["artifact_days"], 2)

    def test_restore_with_remap_and_session_root_writes_and_reads_back(self):
        package = self.package()
        new_cwd = self.box / "moved" / "alpha"
        new_sessions = self.box / "newsessions"
        done = self.run_cli(
            "restore", "--package", str(package), "--target", str(self.dest),
            "--yes", "--remap", f"alpha.cwd={new_cwd}",
            "--session-root", str(new_sessions), "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        allow = json.loads((self.dest / "allowlist.json").read_text(encoding="utf-8"))
        self.assertEqual(allow["projects"]["alpha"]["cwd"], str(new_cwd))
        doc = json.loads((self.dest / "config" / "agent.json")
                         .read_text(encoding="utf-8"))
        self.assertEqual(doc["paths"]["sessions_dir"], str(new_sessions))

    def test_a_bad_remap_exits_non_zero_and_writes_nothing(self):
        package = self.package()
        done = self.run_cli("restore", "--package", str(package),
                            "--target", str(self.dest), "--yes",
                            "--remap", "alpha.cwd", "--json")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("bad_remap", done.stdout + done.stderr)
        self.assertFalse(self.dest.exists())

    def test_a_config_only_export_exits_non_zero(self):
        done = self.run_cli("export", "--root", str(self.src),
                            "--out", str(self.out), "--mode", "config_only")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("full", done.stderr + done.stdout)

    def test_neither_the_preview_nor_the_result_prints_the_auth_body(self):
        secret = "ghp_" + "H" * 24
        auth = self.src / "auth" / "projects" / "alpha.env"
        auth.parent.mkdir(parents=True)
        auth.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        exported = self.run_cli("export", "--root", str(self.src),
                                "--out", str(self.out), "--include-auth",
                                "--json")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertNotIn(secret, exported.stdout)
        package = json.loads(exported.stdout)["evidence"]["package"]
        previewed = self.run_cli("restore", "--package", package,
                                 "--target", str(self.dest), "--dry-run",
                                 "--remap",
                                 f"alpha.cwd={self.box / 'work' / 'alpha'}",
                                 "--session-root", str(self.box / "sessions"),
                                 "--json")
        self.assertEqual(previewed.returncode, 0, previewed.stderr)
        self.assertNotIn(secret, previewed.stdout)
        self.assertNotIn("GITHUB_TOKEN", previewed.stdout)
        self.assertIn('"auth_files": 1', previewed.stdout)


class MaterializedTarget(_Base):
    """What the target reads after a restore: its own paths, nothing from here.

    The restore used to write binding tokens (``root://``) and call that done,
    which no deployment can open. These cases read the **written files** and the
    real CLI's exit code, because a function-level assertion cannot tell whether
    an operator's command refuses.
    """

    def test_a_missing_remap_refuses_the_order_and_writes_nothing(self):
        package = self.package()
        done = self.run_cli(
            "restore", "--package", str(package), "--target", str(self.dest),
            "--yes", "--session-root", str(self.box / "sessions"), "--json")
        self.assertNotEqual(done.returncode, 0)
        out = json.loads(done.stdout)
        self.assertEqual(out["code"], "preview_refused")
        self.assertTrue(any("alpha.cwd" in line for line in out["errors"]))
        self.assertFalse(self.dest.exists())

    def test_a_missing_session_root_refuses_the_order_and_writes_nothing(self):
        package = self.package()
        done = self.run_cli(
            "restore", "--package", str(package), "--target", str(self.dest),
            "--yes", "--remap",
            f"alpha.cwd={self.box / 'work' / 'alpha'}", "--json")
        self.assertNotEqual(done.returncode, 0)
        out = json.loads(done.stdout)
        self.assertTrue(any("sessions_dir" in line for line in out["errors"]))
        self.assertFalse(self.dest.exists())

    def test_two_projects_keep_their_own_cwd_and_rules(self):
        for key in ("alpha", "beta"):
            _write(self.src / "rules" / key / "worker.md", {"project": key})
        _write(self.src / "allowlist.json", {
            "schema_version": 1,
            "projects": {key: {"repo": f"owner/{key}",
                               "cwd": str(self.box / "work" / key),
                               "rules_root": str(self.src / "rules" / key)}
                         for key in ("alpha", "beta")},
        })
        package = self.package()
        done = self.run_cli(
            "restore", "--package", str(package), "--target", str(self.dest),
            "--yes", "--remap", f"alpha.cwd={self.box / 'work' / 'alpha'}",
            "--remap", f"beta.cwd={self.box / 'moved' / 'beta'}",
            "--session-root", str(self.box / "sessions"), "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        specs = {key: json.loads((self.dest / "projects" / key / "spec.json")
                                 .read_text(encoding="utf-8"))
                 for key in ("alpha", "beta")}
        self.assertEqual(specs["alpha"]["cwd"], str(self.box / "work" / "alpha"))
        self.assertEqual(specs["beta"]["cwd"], str(self.box / "moved" / "beta"))
        for key in ("alpha", "beta"):
            with self.subTest(key=key):
                self.assertEqual(
                    specs[key]["rules_root"],
                    str(self.dest / "projects" / key / "rules"))
                self.assertTrue((self.dest / "projects" / key / "rules"
                                 / "worker.md").is_file())
        # The rules are the ones that project declared, not the other's.
        self.assertEqual(json.loads((self.dest / "projects" / "beta" / "rules"
                                     / "worker.md").read_text(encoding="utf-8")),
                         {"project": "beta"})

    def test_the_auth_payload_never_lands_in_the_target_or_the_result(self):
        secret = "ghp_" + "J" * 24
        auth = self.src / "auth" / "projects" / "alpha.env"
        auth.parent.mkdir(parents=True)
        auth.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        exported = self.run_cli("export", "--root", str(self.src),
                                "--out", str(self.out), "--include-auth", "--json")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        package = json.loads(exported.stdout)["evidence"]["package"]
        done = self.run_cli(
            "restore", "--package", package, "--target", str(self.dest),
            "--yes", "--remap", f"alpha.cwd={self.box / 'work' / 'alpha'}",
            "--session-root", str(self.box / "sessions"), "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(secret, done.stdout)
        self.assertNotIn("GITHUB_TOKEN", done.stdout)
        written = "".join(path.read_text(encoding="utf-8", errors="replace")
                          for path in self.dest.rglob("*") if path.is_file())
        self.assertNotIn(secret, written)
        self.assertFalse((self.dest / "auth").exists())


if __name__ == "__main__":
    unittest.main()
