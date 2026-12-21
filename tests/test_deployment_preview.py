"""P2-2: the preview of importing a deployment package, and its v3 bindings.

Why this file exists
--------------------
The preview's job is to answer "what would change" **without** writing, so each
class below pins one thing a wrong answer would cost: a package that never
verified being previewed anyway, a target overwritten despite different bytes, a
v3 document and a legacy document being rewritten by two rules at once, and an
unbound ``cwd``/session/runtime being reported as a warning instead of a refusal
that leaves the target untouched.

The fixture is a P2-1 package written by :func:`super_agent.deployment_export.
export` -- the real writer, not a hand-made directory -- so the preview is tested
against the bytes it will actually receive.

Run: ``python -m pytest tests/test_deployment_preview.py -q``
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from super_agent import (deployment_bindings, deployment_export,
                         deployment_manifest, deployment_preview)

DAY = 86400


def _write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _snapshot(root: Path) -> dict:
    """``rel -> bytes`` for everything under ``root``: "did the target change"."""
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


class _Base(unittest.TestCase):
    """A source workbench, a P2-1 package of it, and an empty target."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.box = Path(self._tmp.name)
        self.src = self.box / "src"
        self.out = self.box / "out"
        self.dest = self.box / "dest"
        self.dest.mkdir()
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
                                   "cwd": str(self.box / "work" / "alpha"),
                                   "issues": [1]}},
        })
        for key in ("alpha",):
            runtime = self.src / "projects" / key / "runtime"
            _write(runtime / "index.json", {"schema_version": 1})
            _write(runtime / "source_identity.json", {"provider": "github"})

    def package(self) -> Path:
        out = deployment_export.export(self.src, out=self.out,
                                       clock=lambda: 1_700_000_000)
        self.assertTrue(out["ok"], out["errors"])
        return Path(out["evidence"]["package"])

    def preview(self, package=None, target=None, **kwargs) -> dict:
        """A preview with the two answers the target cannot derive: cwd, sessions."""
        kwargs.setdefault("remaps", {"alpha.cwd": str(self.box / "moved" / "alpha")})
        kwargs.setdefault("session_root", str(self.box / "newsessions"))
        return deployment_preview.preview(package or self.package(),
                                          target or self.dest, **kwargs)


class VerifiedFirst(_Base):
    """A package that does not verify never becomes a preview."""

    def test_a_tampered_package_is_refused_before_the_target_is_read(self):
        package = self.package()
        (package / "control" / "engine.json").write_text('{"x": 1}\n',
                                                         encoding="utf-8")
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_invalid")
        self.assertIn("verify", out["evidence"])

    def test_a_missing_package_directory_is_refused(self):
        out = self.preview(self.box / "nope")
        self.assertEqual(out["code"], "package_invalid")

    def test_package_and_target_are_required(self):
        self.assertEqual(deployment_preview.preview("", str(self.dest))["code"],
                         "package_required")
        self.assertEqual(deployment_preview.preview(str(self.out), "")["code"],
                         "target_required")


class TargetComparison(_Base):
    """Same bytes are skipped, different bytes are a conflict, never a write."""

    def test_a_clean_target_has_no_conflict_and_identical_is_empty(self):
        out = self.preview()
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["conflicts"], [])
        self.assertEqual(out["evidence"]["identical"], [])

    def test_an_identical_file_is_reported_as_skipped_not_conflicting(self):
        package = self.package()
        row = next(r for r in deployment_manifest.read(package)["files"]
                   if r["path"].endswith("projects/alpha/runtime/index.json"))
        here = self.dest / row["path"]
        here.parent.mkdir(parents=True)
        here.write_bytes((package / row["path"]).read_bytes())
        out = self.preview(package)
        self.assertIn(row["path"], out["evidence"]["identical"])
        self.assertNotIn(row["path"],
                         [c["path"] for c in out["evidence"]["conflicts"]])

    def test_a_same_name_different_bytes_file_is_a_conflict(self):
        package = self.package()
        here = self.dest / "projects/alpha/runtime/index.json"
        here.parent.mkdir(parents=True)
        here.write_text('{"different": true}\n', encoding="utf-8")
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "conflict")
        self.assertEqual(out["evidence"]["conflicts"][0]["reason"], "同名不同内容")
        # Nothing was written: the conflicting file still holds its own bytes.
        self.assertEqual(here.read_text(encoding="utf-8"),
                         '{"different": true}\n')

    def test_a_directory_where_the_package_has_a_file_is_a_conflict(self):
        package = self.package()
        (self.dest / "engine.json").mkdir()
        out = self.preview(package)
        self.assertEqual(out["code"], "conflict")

    def test_a_preview_writes_nothing_into_the_target(self):
        self.preview()
        self.assertEqual(list(self.dest.iterdir()), [])


class PathSafety(_Base):
    """Traversal, absolute injection and a symlink escape are refused."""

    def _rewrite_manifest(self, package: Path, edit) -> None:
        manifest = deployment_manifest.read(package)
        edit(manifest)
        deployment_manifest.write(package, manifest)

    def test_a_traversal_entry_in_the_manifest_is_refused(self):
        package = self.package()
        row = next(r for r in deployment_manifest.read(package)["files"]
                   if r["path"].endswith("engine.json"))
        (self.box / "outside.txt").write_text("x\n", encoding="utf-8")
        self._rewrite_manifest(package, lambda m: m["files"].append(
            {"path": "../outside.txt", "bytes": 2,
             "sha256": deployment_manifest.digest_of(self.box / "outside.txt")}))
        out = self.preview(package)
        self.assertEqual(out["code"], "path_escape")
        self.assertTrue(any("../outside.txt" in e for e in out["errors"]))
        self.assertTrue(row)  # the fixture is otherwise intact

    def test_an_absolute_entry_in_the_manifest_is_refused(self):
        package = self.package()
        self._rewrite_manifest(package, lambda m: m["files"].append(
            {"path": "C:/windows/system.ini", "bytes": 0,
             "sha256": "sha256:" + "0" * 64}))
        out = self.preview(package)
        self.assertEqual(out["code"], "path_escape")

    def test_a_linked_target_directory_that_escapes_is_refused(self):
        package = self.package()
        outside = self.box / "outside"
        outside.mkdir()
        link = self.dest / "projects"
        self._link(outside, link)
        out = self.preview(package)
        self.assertEqual(out["code"], "path_escape")

    def _link(self, target: Path, link: Path) -> None:
        """A directory link: a symlink, or a junction when Windows forbids one.

        Both resolve outside the root, and :func:`deployment_bindings.escapes`
        answers on the resolved path, so the rule is the same for each.
        """
        try:
            os.symlink(target, link, target_is_directory=True)
            return
        except (OSError, NotImplementedError):
            pass
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, text=True)
        if created.returncode != 0:
            self.skipTest(f"this platform cannot link directories: {created.stderr}")


class V3Bindings(_Base):
    """v3 documents are bound; legacy documents keep the old rewrite; no mixing."""

    def test_a_v3_document_binds_root_project_and_session(self):
        out = self.preview()
        self.assertTrue(out["ok"], out["errors"])
        rows = {row["key"]: row for row in out["evidence"]["config_changes"]}
        # The binding is the audit spelling; the value that reaches disk is the
        # target's absolute path, and no protocol survives in it.
        self.assertEqual(rows["engine.workbench_root"]["binding"], "root://")
        self.assertEqual(rows["engine.workbench_root"]["after"], str(self.dest))
        self.assertEqual(rows["paths.sessions_dir"]["after"],
                         str(self.box / "newsessions"))
        self.assertEqual(rows["projects.alpha.cwd"]["after"],
                         str(self.box / "moved" / "alpha"))
        self.assertNotIn("://", json.dumps([row["after"] for row in rows.values()]))
        self.assertEqual(out["evidence"]["mode"], "v3")

    def test_a_legacy_document_is_rewritten_relative_to_the_target(self):
        package = self.package()
        self._replace_doc(package, "control/config/agent.json", {
            "schema_version": 2,
            "engine": {"workbench_root": str(self.src / "data")},
        })
        self._replace_doc(package, "control/allowlist.json", {
            "schema_version": 1,
            "projects": {"alpha": {"repo": "owner/alpha",
                                   "cwd": str(self.src / "work" / "alpha")}},
        })
        out = self.preview(package)
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["evidence"]["mode"], "legacy")
        after = {r["key"]: r["after"] for r in out["evidence"]["config_changes"]}
        self.assertEqual(after["engine.workbench_root"], "data")
        self.assertNotIn("root://", json.dumps(out["evidence"]["config_changes"]))

    def test_a_legacy_remap_answers_the_leaf_it_names(self):
        """A ``--remap`` must not be refused by the row it just answered.

        Measured on a real export: the change row said the new cwd, the
        unresolved row still quoted the old one, and the restore stopped at
        ``preview_refused`` — the operator had given the answer and the preview
        ignored it.
        """
        package = self.package()
        old_cwd = str(self.src / "work" / "alpha")
        self._replace_doc(package, "control/allowlist.json", {
            "schema_version": 1,
            "projects": {"alpha": {"repo": "owner/alpha", "cwd": old_cwd}},
        })
        new_cwd = str(self.dest / "work" / "alpha")
        out = self.preview(package, remaps={"alpha.cwd": new_cwd})
        self.assertTrue(out["ok"], out["errors"])
        unresolved = out["evidence"]["unresolved"]
        self.assertEqual([r for r in unresolved if r["key"].endswith("alpha.cwd")], [],
                         f"the remap was ignored: {unresolved}")

    def _replace_doc(self, package: Path, rel: str, doc) -> None:
        """Write ``doc`` into the package and re-hash it in the manifest."""
        path = package / rel
        _write(path, doc)
        manifest = deployment_manifest.read(package)
        manifest["files"] = [r for r in manifest["files"] if r["path"] != rel]
        manifest["files"].append({"path": rel, "bytes": path.stat().st_size,
                                  "sha256": deployment_manifest.digest_of(path)})
        deployment_manifest.write(package, manifest)

    def test_a_v3_document_carrying_an_unowned_runtime_root_is_refused_whole(self):
        package = self.package()
        self._replace_doc(package, "control/config/agent.json", {
            "schema_version": 3,
            "engine": {"workbench_root": str(self.src),
                       "runtime_root": "/elsewhere/runtime"},
        })
        before = _snapshot(self.dest)
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "unresolved_binding")
        self.assertTrue(any(row["key"] == "engine.runtime_root"
                            and row["binding_required"]
                            for row in out["evidence"]["unresolved"]))
        # The whole order is refused, and a refusal leaves the target as it was.
        self.assertEqual(_snapshot(self.dest), before)

    def test_a_v3_document_binds_its_own_declared_cwd_even_from_outside_the_root(self):
        """The declared ``cwd`` is the remap: it needs no source-root match."""
        package = self.package()
        self._replace_doc(package, "control/allowlist.json", {
            "schema_version": 3,
            "projects": {"alpha": {"repo": "owner/alpha",
                                   "cwd": "/nowhere/else/alpha"}},
        })
        out = self.preview(package)
        self.assertTrue(out["ok"], out["errors"])
        after = {r["key"]: r["after"] for r in out["evidence"]["config_changes"]}
        self.assertEqual(after["projects.alpha.cwd"],
                         str(self.box / "moved" / "alpha"))

    def test_a_v3_cwd_needs_a_remap_and_is_refused_without_one(self):
        """``project://alpha/cwd`` is a question only the operator answers."""
        out = self.preview(remaps={}, session_root=str(self.box / "newsessions"))
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "unmaterialized")
        self.assertTrue(any("alpha.cwd" in line for line in out["errors"]))

    def test_a_v3_session_root_needs_an_answer_and_is_refused_without_one(self):
        out = self.preview(remaps={"alpha.cwd": str(self.box / "moved" / "alpha")},
                           session_root="")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "unmaterialized")
        self.assertTrue(any("sessions_dir" in line for line in out["errors"]))

    def test_a_binding_below_v3_is_mixed_and_refused(self):
        package = self.package()
        self._replace_doc(package, "control/engine.json",
                          {"schema_version": 1, "workbench_root": "root://"})
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertTrue(any("不混用" in e for e in out["errors"]))


class WindowAndSecrets(_Base):
    """The preview shows the retention window and never the auth body."""

    def test_the_retention_window_is_reported(self):
        package = deployment_export.export(self.src, out=self.out,
                                           history_days=30, artifact_days=7,
                                           clock=lambda: 1_700_000_000)
        out = self.preview(Path(package["evidence"]["package"]))
        window = out["evidence"]["retention"]
        self.assertEqual(window["history_days"], 30)
        self.assertEqual(window["artifact_days"], 7)
        self.assertTrue(window["measured_at"])

    def test_the_auth_payload_body_never_reaches_the_preview(self):
        secret = "ghp_" + "D" * 24
        auth = self.src / "auth" / "projects" / "alpha.env"
        auth.parent.mkdir(parents=True)
        auth.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8")
        out = deployment_export.export(self.src, out=self.out, include_auth=True,
                                       clock=lambda: 1_700_000_000)
        self.assertTrue(out["ok"], out["errors"])
        preview = self.preview(Path(out["evidence"]["package"]))
        text = json.dumps(preview, ensure_ascii=False)
        self.assertNotIn(secret, text)
        self.assertNotIn("GITHUB_TOKEN", text)
        self.assertTrue(preview["evidence"]["contains_credentials"])
        self.assertEqual(preview["evidence"]["auth_files"], 1)


class BindingParser(unittest.TestCase):
    """The token grammar itself, one refusal per way a binding can lie."""

    def test_the_three_schemes_parse(self):
        self.assertEqual(deployment_bindings.parse("root://data")[0],
                         {"scheme": "root", "rel": "data"})
        self.assertEqual(deployment_bindings.parse("project://a/runtime")[0],
                         {"scheme": "project", "key": "a", "field": "runtime"})
        self.assertEqual(deployment_bindings.parse("session://root")[0],
                         {"scheme": "session", "target": "root"})

    def test_dotdot_and_absolute_inside_a_binding_are_refused(self):
        for bad in ("root://../x", "root://C:/x", "root:///etc/passwd"):
            with self.subTest(bad=bad):
                self.assertTrue(deployment_bindings.parse(bad)[1])

    def test_a_project_key_that_is_a_path_is_refused(self):
        for bad in ("project://../cwd", "project://a/b/cwd",
                    "project:///cwd", "project://C:/cwd"):
            with self.subTest(bad=bad):
                self.assertTrue(deployment_bindings.parse(bad)[1])

    def test_an_unknown_project_field_is_refused(self):
        self.assertTrue(deployment_bindings.parse("project://a/model")[1])

    def test_session_only_binds_root(self):
        self.assertTrue(deployment_bindings.parse("session://project")[1])

    def test_a_plain_value_is_not_a_binding(self):
        self.assertEqual(deployment_bindings.parse("D:/work"), (None, ""))


if __name__ == "__main__":
    unittest.main()
