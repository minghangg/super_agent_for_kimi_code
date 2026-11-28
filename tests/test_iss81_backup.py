"""#81 里程碑 2a: ``backup_create`` and ``backup_verify`` against their ruling.

Why this file exists
--------------------
The裁决 (cid 7246570564) states six hard criteria and says the previous round
"changed too much at once, so QA could only spot-check". Each criterion is
therefore one class below, driven through ``cli.main([...])`` where a script
would drive it -- a service-level case cannot see a command that was never
registered, which is the failure (#81 里程碑 1 P1-1) this project already paid
for once.

Seven criteria, one class each:

1. ``NoCredentialsInTheDefaultPackage``  -- a real token-shaped value anywhere is
   never packaged, and the manifest says ``contains_credentials: false``.
2. ``TamperingIsRefused``               -- one byte changed ⇒ verify names the file.
3. ``NoConsistentSnapshotUnderALiveEngine`` -- a live holder ⇒ ``config_only``
   (``auto``) or ``engine_live`` (``full``), never a silent "full".
4. ``AFailureIsNotASuccess``            -- an unwritable target returns
   ``ok: false`` with the reason and leaves no half-built package.
5. ``TheManifestIsTheOnlyIndex``        -- an unlisted file, or a listed missing
   one, fails verify.
6. ``TheResultShape``                   -- all six keys, on success and failure.
7. ``TheCommandsAreWired``              -- ``backup``/``backup-verify`` are real
   subcommands with the documented exit codes.

Run: ``python -m pytest tests/test_iss81_backup.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import (
    agent_config,
    cli,
    pidlock,
    workbench_backup_create,
    workbench_backup_paths,
    workbench_backup_verify,
    workbench_layout,
    workbench_result,
    workbench_root,
    workbench_service,
)

#: A credential-shaped value, assembled so this file's own bytes never carry it
#: (``tools/privacy_gate.py`` scans tracked files, and a test fixture is a
#: tracked file). The shape is what the scan looks for, not the digits.
FAKE_TOKEN = "ghp_" + "A" * 24

#: The keys every service answer must carry (裁决 硬判据 6).
SHAPE = set(workbench_result.KEYS)


class _Base(unittest.TestCase):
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

    # ---------------------------------------------------------------- helpers
    def workbench(self, name="wb") -> Path:
        """A built workbench, with a runtime file so ``full`` has something."""
        root = self.root / name
        workbench_service.init(str(root))
        (root / "data" / "index.json").write_text(
            json.dumps({"version": 1, "assignments": {}}), encoding="utf-8")
        (root / "data" / "events.jsonl").write_text(
            '{"event": "round"}\n', encoding="utf-8")
        return root

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def package(self, root, **kwargs) -> tuple[dict, Path]:
        out = workbench_service.backup_create(str(root), **kwargs)
        self.assertTrue(out["ok"], out["errors"])
        return out, Path(out["evidence"]["package"])

    def manifest(self, pkg: Path) -> dict:
        return json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))


class NoCredentialsInTheDefaultPackage(_Base):
    """硬判据 1: the default package carries no credential, and says so."""

    def test_a_token_in_the_auth_directory_is_never_packaged(self):
        root = self.workbench()
        (root / "auth" / "github.env").write_text(
            f"GITHUB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
        out, pkg = self.package(root)
        self.assertFalse(self.manifest(pkg)["contains_credentials"])
        self.assertFalse((pkg / "files" / "auth").exists())
        self.assertIn("credentials", out["evidence"]["excluded_reasons"])
        self.assertIn("auth/", [row["path"] for row in
                                self.manifest(pkg)["excluded"]])

    def test_the_token_value_is_not_in_any_packaged_byte(self):
        root = self.workbench()
        (root / "auth" / "github.env").write_text(
            f"GITHUB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
        (out, pkg) = self.package(root)
        for path in pkg.rglob("*"):
            if path.is_file():
                self.assertNotIn(FAKE_TOKEN.encode(),
                                 path.read_bytes(), f"{path} carries the token")
        self.assertNotIn(FAKE_TOKEN, json.dumps(out, ensure_ascii=False))

    def test_a_token_pasted_into_a_config_is_left_out_and_named(self):
        # The path rule catches the credential where it belongs; this is the one
        # pasted into a file that *is* backed up. Refusing the whole backup would
        # withhold every other file, so the carrier is skipped by content rule.
        root = self.workbench()
        (root / "engine.json").write_text(
            json.dumps({"role": "supervisor", "github_token": FAKE_TOKEN}),
            encoding="utf-8")
        out, pkg = self.package(root)
        excluded = {row["path"]: row["reason"] for row in
                    self.manifest(pkg)["excluded"]}
        self.assertEqual(excluded.get("engine.json"), "content:github_token")
        self.assertNotIn("engine.json", [row["path"] for row in
                                         self.manifest(pkg)["files"]])
        self.assertFalse(self.manifest(pkg)["contains_credentials"])
        self.assertIn("content:github_token", out["evidence"]["excluded_reasons"])

    def test_an_env_assignment_is_a_carrier(self):
        root = self.workbench()
        (root / "handoff" / "notes.md").write_text(
            f"export GITHUB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
        _out, pkg = self.package(root)
        excluded = {row["path"]: row["reason"] for row in
                    self.manifest(pkg)["excluded"]}
        self.assertEqual(excluded.get("handoff/notes.md"), "content:env_assignment")


class TamperingIsRefused(_Base):
    """硬判据 2: one changed byte fails verify and names the file."""

    def test_one_byte_fails_and_names_the_file(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        self.assertTrue(workbench_service.backup_verify(str(pkg))["ok"])
        target = pkg / "files" / "engine.json"
        target.write_bytes(target.read_bytes() + b" ")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "verify_failed")
        self.assertTrue(any("engine.json" in line for line in out["errors"]),
                        out["errors"])

    def test_the_cli_exits_one_and_prints_the_path(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        target = pkg / "files" / "allowlist.json"
        target.write_bytes(target.read_bytes().replace(b"1", b"2", 1))
        rc, _out, err = self.run_cli(["backup-verify", "--package", str(pkg)])
        self.assertEqual(rc, 1)
        self.assertIn("allowlist.json", err)


class NoConsistentSnapshotUnderALiveEngine(_Base):
    """硬判据 3: a live writer never yields a package called "full"."""

    def _live(self, root: Path) -> None:
        """A real holder: the pid file an engine writes for itself.

        Built through :class:`super_agent.pidlock.PidLock` rather than hand-rolled
        JSON, because liveness is "pid alive **and** command line still matches",
        and a made-up hash would prove only that the string differs.
        """
        lock = pidlock.PidLock(root / "data" / "engine.pid")
        acquired, _info = lock.try_acquire()
        self.assertTrue(acquired, "the test process could not claim the pid file")

    def test_auto_falls_back_to_config_only_and_says_so(self):
        root = self.workbench()
        self._live(root)
        out = workbench_service.backup_create(str(root))
        self.assertTrue(out["ok"])
        self.assertEqual(out["code"], "config_only")
        self.assertEqual(out["evidence"]["mode"], "config_only")
        self.assertTrue(out["warnings"])

    def test_full_refuses_instead_of_shipping_a_torn_package(self):
        root = self.workbench()
        self._live(root)
        out = workbench_service.backup_create(str(root), mode="full")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "engine_live")
        self.assertIn("pid", out["errors"][0])

    def test_config_only_leaves_the_runtime_state_out(self):
        root = self.workbench()
        self._live(root)
        _out, pkg = self.package(root, mode="config_only")
        paths = [row["path"] for row in self.manifest(pkg)["files"]]
        self.assertIn("config/agent.json", paths)
        self.assertFalse([p for p in paths if p.startswith("data/")], paths)

    def test_a_stale_pid_does_not_block_a_full_backup(self):
        # A crashed engine leaves its pid file; refusing there would make the
        # backup impossible exactly when it is worth most.
        root = self.workbench()
        (root / "data" / "engine.pid").write_text(json.dumps({
            "pid": 999999, "started_at": "2026-11-29T00:00:00",
            "cmdline_hash": "x"}), encoding="utf-8")
        out = workbench_service.backup_create(str(root), mode="full")
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["mode"], "full")


class AFailureIsNotASuccess(_Base):
    """硬判据 4: an unwritable target is ``ok: false``, and no half package."""

    def test_an_unwritable_out_directory_leaves_nothing_behind(self):
        root = self.workbench()
        blocked = self.root / "blocked"
        blocked.mkdir()
        (blocked / "file").write_text("x", encoding="utf-8")
        # A *file* where the package directory should go: ``mkdir`` fails with
        # NotADirectoryError whether or not the process can write at all, so the
        # case is portable (Windows ignores mode bits on directories).
        out = workbench_service.backup_create(str(root),
                                             out=str(blocked / "file" / "pkg"))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        self.assertTrue(out["errors"])
        self.assertIn("blocked", out["errors"][0])

    def test_no_stage_directory_survives_a_failed_write(self):
        root = self.workbench()
        out_dir = self.root / "out"
        out_dir.mkdir()
        (out_dir / "occupied").mkdir()
        (out_dir / "occupied" / "pkg").write_text("x", encoding="utf-8")
        before = sorted(p.name for p in out_dir.iterdir())
        out = workbench_service.backup_create(
            str(root), out=str(out_dir / "occupied" / "pkg"))
        self.assertFalse(out["ok"])
        self.assertEqual(sorted(p.name for p in out_dir.iterdir()), before)
        self.assertFalse(list(out_dir.rglob(".stage-*")))

    def test_a_missing_root_is_a_named_refusal(self):
        out = workbench_service.backup_create(str(self.root / "absent"))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "root_missing")


class TheManifestIsTheOnlyIndex(_Base):
    """硬判据 5: presence without registration is a failure, either way."""

    def test_an_unlisted_file_fails_verify(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        (pkg / "files" / "smuggled.json").write_text("{}", encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "unlisted_file")
        self.assertIn("smuggled.json", out["errors"][0])

    def test_a_listed_but_missing_file_fails_verify(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        (pkg / "files" / "engine.json").unlink()
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("engine.json" in line for line in out["errors"]))

    def test_a_package_without_a_manifest_is_refused(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        (pkg / "manifest.json").unlink()
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "manifest_missing")

    def test_an_unreadable_manifest_is_refused_not_defaulted(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        (pkg / "manifest.json").write_text("{not json", encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "manifest_unreadable")

    def test_an_unknown_format_is_refused(self):
        root = self.workbench()
        _out, pkg = self.package(root)
        doc = self.manifest(pkg)
        doc["format_version"] = 99
        (pkg / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "format_unsupported")

    def test_a_credential_in_the_package_fails_verify(self):
        # Belts and braces: create never puts one there, and verify re-scans the
        # bytes rather than trusting the manifest's ``contains_credentials``.
        root = self.workbench()
        _out, pkg = self.package(root)
        hidden = pkg / "files" / "handoff" / "x.md"
        hidden.parent.mkdir(parents=True, exist_ok=True)
        hidden.write_text(f"GITHUB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
        doc = self.manifest(pkg)
        doc["files"].append({"path": "handoff/x.md",
                             "bytes": hidden.stat().st_size,
                             "sha256": workbench_backup_create.sha256_file(hidden)})
        (pkg / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("凭据" in line for line in out["errors"]))


class TheResultShape(_Base):
    """硬判据 6: one shape, on success and on every failure."""

    def test_success_carries_all_keys(self):
        root = self.workbench()
        out = workbench_service.backup_create(str(root))
        self.assertEqual(set(out), SHAPE)
        self.assertTrue(out["operation_id"])

    def test_failure_carries_all_keys(self):
        out = workbench_service.backup_create(str(self.root / "absent"))
        self.assertEqual(set(out), SHAPE)
        self.assertTrue(out["errors"])

    def test_verify_carries_all_keys(self):
        out = workbench_service.backup_verify(str(self.root / "absent"))
        self.assertEqual(set(out), SHAPE)

    def test_the_manifest_names_the_run_that_wrote_it(self):
        root = self.workbench()
        out, pkg = self.package(root)
        self.assertEqual(self.manifest(pkg)["operation_id"], out["operation_id"])


class AManifestEntryCannotLeaveThePackage(_Base):
    """QA P0 (cid 7246921728): an entry is a member only if it lives inside.

    The reproduction was ``checked=2, errors=[]`` on a package whose payload
    never held the file: the verifier joined ``../../../outside.txt`` to
    ``<pkg>/files`` and hashed a file outside the package, so a hash that matched
    anything made the package "verified". Driven through ``cli.main`` because
    that is how 2b will call it.

    The third case is the one that catches a partial fix: with the outside file
    **absent**, a traversal entry must still be reported as a traversal, not as
    "listed but missing". If the message changes depending on whether some file
    outside happens to exist, the code is still reading outside.
    """

    def _package(self) -> Path:
        return self.package(self.workbench())[1]

    def _inject(self, pkg: Path, rel: str, *, create: bool = True) -> dict:
        outside = self.root / "outside.txt"
        if create:
            outside.write_text("NOT-IN-PACKAGE\n", encoding="utf-8")
        entry = {"path": rel, "bytes": 15,
                 "sha256": "sha256:" + "0" * 64}
        if create:
            entry["sha256"] = workbench_backup_create.sha256_file(outside)
            entry["bytes"] = outside.stat().st_size
        doc = self.manifest(pkg)
        doc["files"].append(entry)
        (pkg / "manifest.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return doc

    def test_a_relative_escape_is_refused_even_when_the_target_exists(self):
        pkg = self._package()
        self._inject(pkg, "../../../outside.txt")
        rc, _out, err = self.run_cli(["backup-verify", "--package", str(pkg)])
        self.assertEqual(rc, 1)
        self.assertIn("越出包目录", err)
        self.assertIn("outside.txt", err)

    def test_an_absolute_path_is_refused_even_when_the_target_exists(self):
        pkg = self._package()
        self._inject(pkg, str(self.root / "outside.txt").replace("\\", "/"))
        rc, _out, err = self.run_cli(["backup-verify", "--package", str(pkg)])
        self.assertEqual(rc, 1)
        self.assertIn("绝对路径", err)

    def test_a_traversal_is_refused_even_when_no_such_file_exists(self):
        pkg = self._package()
        self._inject(pkg, "../../../absent.txt", create=False)
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("越出包目录" in line for line in out["errors"]),
                        out["errors"])
        self.assertFalse(any("包里没有" in line for line in out["errors"]),
                         "traversal reported as 'missing' means it was resolved")

    def test_the_checked_count_never_includes_an_outside_file(self):
        pkg = self._package()
        before = self.manifest(pkg)["counts"]["files"]
        self._inject(pkg, "../../../outside.txt")
        out = workbench_service.backup_verify(str(pkg))
        self.assertLessEqual(out["evidence"]["checked"], before)

    def test_a_directory_entry_cannot_escape_either(self):
        pkg = self._package()
        doc = self.manifest(pkg)
        doc["directories"].append("../outside-dir")
        (pkg / "manifest.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("目录路径" in line for line in out["errors"]))

    def test_the_rule_is_textual_not_resolved(self):
        # ``C:/x`` is a legal relative name on POSIX; only a textual check keeps
        # a package verified on one platform and rejected after a move.
        self.assertTrue(workbench_backup_paths.escape_reason("C:/x/y"))
        self.assertTrue(workbench_backup_paths.escape_reason("a/../b"))
        self.assertEqual(workbench_backup_paths.escape_reason("a/b.json"), "")


class EmptyDirectoriesSurviveTheRoundTrip(_Base):
    """QA P1-1: a verified package must restore into an installed workbench.

    ``data/`` and ``handoff/`` are empty on a fresh workbench. They used to
    vanish from the package silently — ``files=1``, ``verify: ok`` — and the
    restore produced a tree ``inspect`` calls "内容缺＝没装好".
    """

    def _bare_workbench(self) -> Path:
        root = self.root / "bare"
        for name in workbench_layout.REQUIRED_DIRS:
            (root / name).mkdir(parents=True)
        (root / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1}), encoding="utf-8")
        return root

    def test_the_manifest_names_the_empty_directories(self):
        _out, pkg = self.package(self._bare_workbench())
        doc = self.manifest(pkg)
        self.assertIn("data", doc["directories"])
        self.assertIn("handoff", doc["directories"])
        self.assertEqual(doc["counts"]["directories"], len(doc["directories"]))

    def test_the_payload_really_holds_them(self):
        _out, pkg = self.package(self._bare_workbench())
        self.assertTrue((pkg / "files" / "data").is_dir())
        self.assertTrue((pkg / "files" / "handoff").is_dir())

    def test_a_restored_tree_is_an_installed_workbench(self):
        _out, pkg = self.package(self._bare_workbench())
        restored = self.root / "restored"
        import shutil
        shutil.copytree(pkg / "files", restored)
        for name in workbench_layout.REQUIRED_DIRS:
            self.assertTrue((restored / name).is_dir(), f"{name}/ did not survive")

    def test_a_manifest_without_the_section_fails_verify(self):
        # An old package cannot rebuild empty directories. Saying so is the whole
        # point: a silent pass is what 2b would then act on.
        _out, pkg = self.package(self.workbench())
        doc = self.manifest(pkg)
        doc.pop("directories")
        (pkg / "manifest.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("directories" in line for line in out["errors"]))

    def test_a_declared_directory_absent_from_the_payload_fails(self):
        _out, pkg = self.package(self._bare_workbench())
        import shutil
        shutil.rmtree(pkg / "files" / "data")
        out = workbench_service.backup_verify(str(pkg))
        self.assertFalse(out["ok"])
        self.assertTrue(any("data" in line for line in out["errors"]))


class TheCommandsAreWired(_Base):
    """The criteria above are only worth their paper if a script can drive them."""

    def test_backup_then_verify_through_the_cli(self):
        root = self.workbench()
        rc, out, _err = self.run_cli(["backup", "--root", str(root)])
        self.assertEqual(rc, 0)
        pkg = next((root / "backups").glob("wb-backup-*"))
        self.assertIn(str(pkg), out)
        rc, out, _err = self.run_cli(["backup-verify", "--package", str(pkg)])
        self.assertEqual(rc, 0)
        self.assertIn("verify ok", out)

    def test_the_backup_root_defaults_to_the_environment(self):
        root = self.workbench()
        os.environ[workbench_root.WORKBENCH_ENV] = str(root)
        rc, out, _err = self.run_cli(["backup"])
        self.assertEqual(rc, 0)
        self.assertIn(str(root / "backups"), out)

    def test_json_is_parseable(self):
        root = self.workbench()
        rc, out, _err = self.run_cli(["backup", "--root", str(root), "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_an_unresolved_root_exits_nonzero_and_guesses_nothing(self):
        rc, _out, err = self.run_cli(["backup"])
        self.assertEqual(rc, 1)
        self.assertIn("SAFKC_WORKBENCH", err)

    def test_a_missing_package_is_a_refusal_not_a_traceback(self):
        rc, _out, err = self.run_cli(["backup-verify",
                                      "--package", str(self.root / "nope")])
        self.assertEqual(rc, 1)
        self.assertIn("nope", err)

    def test_no_verify_argument_is_a_refusal(self):
        out = workbench_service.backup_verify("")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_required")


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
