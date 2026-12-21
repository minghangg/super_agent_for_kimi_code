"""P2-1: the deployment package carries what a migration needs, and nothing else.

Why this file exists
--------------------
A migration package is judged by what it **excludes** as much as by what it
carries: a live pid claim or a credential value makes the restore fail or leak,
and neither is visible in a passing "ok". Each class below pins one of the task
card's acceptance lines, driven through the service call a command would make.

The fixture builds a two-project workbench with dated history, an artifact, a
live claim, a cache and a credential-shaped file, so every rule is exercised on
the same tree and the assertions are about the package, not about the fixture.

Run: ``python -m pytest tests/test_deployment_export.py -q``
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import unittest
from pathlib import Path

from super_agent import deployment_export, deployment_manifest, pidlock

#: A credential-shaped value, assembled so this file's own bytes never carry it
#: (``tools/privacy_gate.py`` scans tracked files, and a fixture is tracked).
FAKE_TOKEN = "ghp_" + "B" * 24

#: A second one for the auth payload, different so a leak names which.
FAKE_AUTH = "ghp_" + "C" * 24

DAY = 86400


class _Tree(unittest.TestCase):
    """A two-project workbench with dated history and every hazard in place."""

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        self.root.mkdir()
        self.now = time.time()
        self._build()

    def tearDown(self):
        self._tmp.cleanup()

    # ---------------------------------------------------------------- fixture
    def write(self, rel: str, text: str, *, mtime: float | None = None) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def write_json(self, rel: str, doc) -> Path:
        return self.write(rel, json.dumps(doc, ensure_ascii=False))

    def _build(self):
        box = Path(self._tmp.name)
        # Control plane.
        self.write_json("config/agent.json",
                        {"schema_version": 2,
                         "github": {"projects": {"alpha": "owner/alpha",
                                                 "beta": "owner/beta"}}})
        self.write_json("engine.json", {"workbench_ui": {"port": 58999}})
        self.write_json("allowlist.json",
                        {"schema_version": 1,
                         "projects": {
                             "alpha": {"repo": "owner/alpha",
                                       "cwd": str(box / "work" / "alpha"),
                                       "rules_root": str(box / "wb" / "layers" / "alpha"),
                                       "issues": [1]},
                             "beta": {"repo": "owner/beta",
                                      "cwd": str(box / "work" / "beta"),
                                      "rules_root": str(box / "wb" / "layers" / "beta"),
                                      "issues": [2]}}})
        self.write("layers/alpha/worker.md", "# alpha worker\n")
        self.write("layers/alpha/nested/qa.md", "# alpha qa\n")
        self.write("layers/beta/worker.md", "# beta worker\n")
        self.write("rules/charters/worker.md", "# worker\n")
        self.write("rules/shared/rules/fail_loud.md", "# fail loud\n")

        for key in ("alpha", "beta"):
            runtime = f"projects/{key}/runtime"
            self.write_json(f"{runtime}/index.json",
                            {"schema_version": 1, "assignments": {key: {"id": key}}})
            self.write_json(f"{runtime}/outbox_state.json",
                            {"actions": {key: {"state": "sent"}}})
            self.write_json(f"{runtime}/cursor.json", {"issue:1": 42})
            self.write_json(f"{runtime}/requirements.json",
                            {"schema_version": 1, "requirements": {}})
            self.write_json(f"{runtime}/sessions.json", {key: {"id": "session_x"}})
            self.write_json(f"{runtime}/issue_sessions.json", {})
            self.write_json(f"{runtime}/source_identity.json",
                            {"provider": "github", "external": {}})
            # History: one recent row, one 90 days old.
            rows = [
                {"ts": self.now - DAY, "type": "recent"},
                {"ts": self.now - 90 * DAY, "type": "old"},
            ]
            self.write(f"{runtime}/events.jsonl",
                       "\n".join(json.dumps(r) for r in rows) + "\n")
            self.write(f"{runtime}/handoff/notes.md", "recent\n")
            # Artifacts: one 2 days old, one 30 days old.
            self.write(f"{runtime}/artifacts/fresh.png", "fresh",
                       mtime=self.now - 2 * DAY)
            self.write(f"{runtime}/artifacts/stale.png", "stale",
                       mtime=self.now - 30 * DAY)
            # Hazards: liveness, live claim, cache, credential carrier.
            self.write_json(f"{runtime}/health.json", {"phase": "running"})
            self.write_json(f"{runtime}/engine.pid", {"pid": 1})
            self.write(f"{runtime}/engine.lock", "")
            self.write_json(f"{runtime}/allowlist.last-good", {"stale": True})
            self.write(f"{runtime}/notes.txt", f"token={FAKE_TOKEN}\n")

    # ---------------------------------------------------------------- helpers
    def package(self, **kwargs) -> dict:
        out = Path(self._tmp.name) / "out"
        kwargs.setdefault("clock", lambda: self.now)
        return deployment_export.export(self.root, out=out, **kwargs)

    def manifest_of(self, out: dict) -> dict:
        return deployment_manifest.read(Path(out["evidence"]["package"]))

    def rels(self, out: dict) -> list[str]:
        return [row["path"] for row in self.manifest_of(out)["files"]]


class FullExport(_Tree):
    """The package shape, and the current state of both projects."""

    def test_both_projects_export_into_their_own_directories(self):
        out = self.package()
        self.assertTrue(out["ok"], out["errors"])
        self.assertEqual(out["code"], "full")
        rels = self.rels(out)
        for key in ("alpha", "beta"):
            for name in ("index.json", "outbox_state.json", "cursor.json",
                         "requirements.json", "sessions.json",
                         "issue_sessions.json", "source_identity.json"):
                self.assertIn(f"projects/{key}/runtime/{name}", rels,
                              f"{key} 的当前状态缺 {name}")

    def test_each_project_records_its_own_runtime_root(self):
        out = self.package()
        projects = {p["key"]: p for p in self.manifest_of(out)["projects"]}
        self.assertEqual(sorted(projects), ["alpha", "beta"])
        self.assertNotEqual(projects["alpha"]["runtime_root"],
                            projects["beta"]["runtime_root"])
        self.assertIn("alpha", projects["alpha"]["runtime_root"])

    def test_the_control_plane_carries_config_and_repo_rules(self):
        rels = self.rels(self.package())
        for rel in ("control/config/agent.json", "control/engine.json",
                    "control/allowlist.json",
                    "control/rules/charters/worker.md"):
            self.assertIn(rel, rels)

    def test_a_live_engine_refuses_full_and_config_only_still_works(self):
        lock = pidlock.PidLock(self.root / "data" / "engine.pid")
        lock.path.parent.mkdir(parents=True, exist_ok=True)
        acquired, info = lock.try_acquire()
        self.assertTrue(acquired, info)
        try:
            refused = self.package(mode="full")
            self.assertFalse(refused["ok"])
            self.assertEqual(refused["code"], "engine_live")
            limited = self.package(mode="config_only")
            self.assertTrue(limited["ok"], limited["errors"])
            self.assertEqual(limited["code"], "config_only")
            self.assertTrue(any("config_only" in w for w in limited["warnings"]))
        finally:
            lock.release()


class Retention(_Tree):
    """History and artifacts are filtered by their own windows, and it is recorded."""

    def test_old_history_rows_are_dropped_and_recent_ones_kept(self):
        out = self.package(history_days=30, artifact_days=7)
        text = (Path(out["evidence"]["package"])
                / "projects/alpha/runtime/events.jsonl").read_text(encoding="utf-8")
        self.assertIn("recent", text)
        self.assertNotIn("old", text)
        dropped = [row for row in self.manifest_of(out)["excluded"]
                   if row["reason"] == "older_than_history"]
        self.assertTrue(dropped, "the dropped rows must be recorded")
        self.assertTrue(any("1rows" in row["path"] for row in dropped))

    def test_markdown_history_uses_its_file_age_not_jsonl_parsing(self):
        self.write("projects/alpha/runtime/handoff/old.md", "old\n",
                   mtime=self.now - 40 * DAY)
        self.write("projects/alpha/runtime/handoff/new.md", "new\n",
                   mtime=self.now - DAY)
        out = self.package(history_days=30, artifact_days=7)
        rels = self.rels(out)
        self.assertNotIn("projects/alpha/runtime/handoff/old.md", rels)
        self.assertIn("projects/alpha/runtime/handoff/new.md", rels)
        reasons = {row["path"]: row["reason"]
                   for row in self.manifest_of(out)["excluded"]}
        self.assertEqual(reasons["projects/alpha/runtime/handoff/old.md"],
                         "older_than_history")

    def test_stale_artifacts_are_excluded_by_the_artifact_window(self):
        out = self.package(history_days=30, artifact_days=7)
        rels = self.rels(out)
        self.assertIn("projects/alpha/runtime/artifacts/fresh.png", rels)
        self.assertNotIn("projects/alpha/runtime/artifacts/stale.png", rels)
        reasons = {row["path"]: row["reason"]
                   for row in self.manifest_of(out)["excluded"]}
        self.assertEqual(
            reasons.get("projects/alpha/runtime/artifacts/stale.png"),
            "older_than_artifacts")

    def test_the_manifest_records_the_window_it_applied(self):
        window = self.manifest_of(self.package(history_days=10,
                                               artifact_days=3))["retention"]
        self.assertEqual(window["history_days"], 10)
        self.assertEqual(window["artifact_days"], 3)
        self.assertIn("history_cutoff", window)
        self.assertIn("artifact_cutoff", window)
        self.assertTrue(window["measured_at"])

    def test_a_zero_day_window_keeps_only_current_state(self):
        out = self.package(history_days=0, artifact_days=0)
        self.assertTrue(out["ok"], out["errors"])
        rels = self.rels(out)
        self.assertNotIn("projects/alpha/runtime/artifacts/fresh.png", rels)
        self.assertIn("projects/alpha/runtime/index.json", rels)


class NothingHazardousIsCarried(_Tree):
    """Liveness, claims, caches and credential carriers never enter the package."""

    def test_no_liveness_or_lock_or_cache_file_is_packaged(self):
        rels = self.rels(self.package())
        for banned in ("health.json", "engine.pid", "engine.lock",
                       "allowlist.last-good"):
            self.assertFalse([r for r in rels if r.endswith(banned)],
                             f"{banned} 不得进包")

    def test_a_credential_carrier_is_excluded_by_content(self):
        out = self.package()
        rels = self.rels(out)
        self.assertFalse([r for r in rels if r.endswith("notes.txt")])
        reasons = {row["path"]: row["reason"]
                   for row in self.manifest_of(out)["excluded"]}
        self.assertTrue(any(v.startswith("content:") for v in reasons.values()),
                        reasons)

    def test_no_issue_or_comment_payload_is_in_the_package(self):
        package = Path(self.package()["evidence"]["package"])
        for path in package.rglob("*"):
            if not path.is_file() or path.name == "manifest.json":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("issue_comment", text, path)
            self.assertNotIn('"comments"', text, path)


class CredentialsAreOptIn(_Tree):
    """``auth/`` is read only when asked for, and its values never reach the manifest."""

    def setUp(self):
        super().setUp()
        self.write("auth/projects/alpha.env", f"GITHUB_TOKEN={FAKE_AUTH}\n")

    def test_the_default_package_has_no_auth_payload(self):
        out = self.package()
        package = Path(out["evidence"]["package"])
        self.assertFalse((package / deployment_manifest.AUTH_NAME).exists())
        self.assertFalse(self.manifest_of(out)["contains_credentials"])
        self.assertEqual(self.manifest_of(out)["auth"]["files"], 0)
        self.assertTrue(any("include-auth" in w for w in out["warnings"]))

    def test_include_auth_writes_a_base64_payload_that_round_trips(self):
        out = self.package(include_auth=True)
        self.assertTrue(out["ok"], out["errors"])
        package = Path(out["evidence"]["package"])
        blob = json.loads((package / deployment_manifest.AUTH_NAME)
                          .read_text(encoding="utf-8"))
        self.assertEqual(len(blob), 1)
        rel, encoded = next(iter(blob.items()))
        self.assertIn("alpha.env", rel)
        decoded = base64.b64decode(encoded).decode("utf-8")
        self.assertIn(FAKE_AUTH, decoded, "base64 必须可恢复")
        self.assertTrue(self.manifest_of(out)["contains_credentials"])

    def test_neither_the_manifest_nor_the_warnings_carry_the_value(self):
        out = self.package(include_auth=True)
        package = Path(out["evidence"]["package"])
        manifest_text = (package / "manifest.json").read_text(encoding="utf-8")
        self.assertNotIn(FAKE_AUTH, manifest_text)
        self.assertNotIn(FAKE_AUTH, json.dumps(out, ensure_ascii=False))
        # The base64 form must not be there either: that is the value in disguise.
        disguised = base64.b64encode(f"GITHUB_TOKEN={FAKE_AUTH}\n".encode()).decode()
        self.assertNotIn(disguised[:40], manifest_text)

    def test_the_manifest_names_files_and_a_digest_but_no_length_per_file(self):
        auth = self.manifest_of(self.package(include_auth=True))["auth"]
        self.assertEqual(auth["files"], 1)
        self.assertEqual(auth["names"], ["alpha.env"])
        self.assertTrue(auth["sha256"].startswith("sha256:"))
        self.assertNotIn("GITHUB_TOKEN", json.dumps(auth))


class TheWriteIsStagedAndVerifiable(_Tree):
    """Staging, atomic rename, and a verifier that refuses tampering."""

    def test_a_complete_package_verifies(self):
        out = self.package()
        verdict = deployment_export.verify(out["evidence"]["package"])
        self.assertTrue(verdict["ok"], verdict["problems"])
        self.assertEqual(verdict["evidence"]["mode"], "full")

    def test_no_staging_directory_survives(self):
        out = self.package()
        leftovers = [p for p in Path(out["evidence"]["package"]).parent.iterdir()
                     if p.name.startswith(deployment_export.STAGE_PREFIX)]
        self.assertEqual(leftovers, [])

    def test_a_changed_byte_fails_verify_and_names_the_file(self):
        out = self.package()
        target = Path(out["evidence"]["package"]) / "projects/alpha/runtime/index.json"
        target.write_text('{"tampered": true}\n', encoding="utf-8")
        verdict = deployment_export.verify(out["evidence"]["package"])
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("index.json" in p for p in verdict["problems"]),
                        verdict["problems"])

    def test_an_unlisted_file_fails_verify(self):
        out = self.package()
        package = Path(out["evidence"]["package"])
        (package / "projects/alpha/runtime/smuggled.txt").write_text(
            "x\n", encoding="utf-8")
        verdict = deployment_export.verify(package)
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("smuggled" in p for p in verdict["problems"]))

    def test_a_missing_listed_file_fails_verify(self):
        out = self.package()
        package = Path(out["evidence"]["package"])
        (package / "projects/beta/runtime/cursor.json").unlink()
        verdict = deployment_export.verify(package)
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("cursor.json" in p for p in verdict["problems"]))

    def test_a_manifest_digest_mismatch_is_reported(self):
        out = self.package()
        package = Path(out["evidence"]["package"])
        manifest = deployment_manifest.read(package)
        manifest["files"][0]["sha256"] = "sha256:" + "0" * 64
        deployment_manifest.write(package, manifest)
        verdict = deployment_export.verify(package)
        self.assertFalse(verdict["ok"])


class Refusals(_Tree):
    """Every refusal names its reason and leaves nothing behind."""

    def test_a_missing_root_is_refused(self):
        out = deployment_export.export(Path(self._tmp.name) / "nope")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "root_missing")

    def test_a_bad_mode_is_refused(self):
        self.assertEqual(self.package(mode="auto")["code"], "bad_mode")

    def test_a_negative_window_is_refused(self):
        out = self.package(history_days=-1)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "bad_window")

    def test_two_projects_sharing_one_runtime_root_are_refused(self):
        """Neither project has its own ``projects/<key>/runtime`` ⇒ both fall to ``data``."""
        import shutil

        shutil.rmtree(self.root / "projects")
        out = self.package(mode="full")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "shared_runtime_root")
        self.assertIn("runtime", " ".join(out["errors"]))

    def test_a_refusal_writes_no_package_directory(self):
        out = Path(self._tmp.name) / "out"
        out.mkdir()
        refused = deployment_export.export(self.root, out=out, mode="auto")
        self.assertFalse(refused["ok"])
        self.assertEqual(list(out.iterdir()), [])


class SingleProjectKeepsTheRootData(_Tree):
    """One project may keep its state at ``<root>/data``; that is not a merge."""

    def test_a_single_project_reads_the_shared_data_root(self):
        import shutil

        shutil.rmtree(self.root / "projects" / "beta")
        shutil.rmtree(self.root / "projects" / "alpha")
        runtime = self.root / "data"
        runtime.mkdir()
        (runtime / "index.json").write_text('{"schema_version": 1}\n',
                                            encoding="utf-8")
        doc = json.loads((self.root / "config/agent.json").read_text(encoding="utf-8"))
        doc["github"]["projects"] = {"alpha": "owner/alpha"}
        (self.root / "config/agent.json").write_text(json.dumps(doc), encoding="utf-8")
        table = json.loads((self.root / "allowlist.json").read_text(encoding="utf-8"))
        table["projects"] = {"alpha": table["projects"]["alpha"]}
        (self.root / "allowlist.json").write_text(json.dumps(table), encoding="utf-8")

        out = self.package(mode="full")
        self.assertTrue(out["ok"], out["errors"])
        projects = self.manifest_of(out)["projects"]
        self.assertEqual(len(projects), 1)
        self.assertEqual(Path(projects[0]["runtime_root"]), runtime)


class ProjectLayer(_Tree):
    """P2-2 wiring: each project's ``spec.json`` and declared rules enter the package.

    The layer is the half a migration cannot reconstruct from the runtime: the
    spec says what the project is and the rules say what it reads. A package that
    carried neither would still verify clean, which is why these assert on the
    packaged bytes and their manifest rows rather than on ``ok``.
    """

    def test_spec_and_rules_are_packaged_and_hashed(self):
        out = self.package()
        self.assertTrue(out["ok"], out["errors"])
        package = Path(out["evidence"]["package"])
        manifest = self.manifest_of(out)
        listed = {row["path"]: row for row in manifest["files"]}
        expected = ("projects/alpha/spec.json",
                    "projects/alpha/rules/worker.md",
                    "projects/alpha/rules/nested/qa.md",
                    "projects/beta/spec.json",
                    "projects/beta/rules/worker.md")
        for rel in expected:
            self.assertIn(rel, listed, f"缺 {rel}")
            path = package / rel
            self.assertEqual(listed[rel]["sha256"],
                             "sha256:" + hashlib.sha256(
                                 path.read_bytes()).hexdigest(), rel)
            self.assertEqual(listed[rel]["bytes"], path.stat().st_size, rel)

        spec = json.loads((package / "projects/alpha/spec.json").read_text(
            encoding="utf-8"))
        self.assertEqual(spec["key"], "alpha")
        self.assertEqual(spec["rules_root"],
                         str(Path(self._tmp.name) / "wb" / "layers" / "alpha"))

    def test_the_count_and_digest_cover_the_layer(self):
        out = self.package()
        manifest = self.manifest_of(out)
        layer_rows = [row for row in manifest["files"]
                      if "/spec.json" in row["path"] or "/rules/" in row["path"]]
        self.assertTrue(layer_rows, manifest["files"])
        # ``files`` is the whole manifest, so the layer is counted, not implied.
        self.assertEqual(manifest["counts"]["files"], len(manifest["files"]))
        self.assertGreaterEqual(manifest["counts"]["files"], len(layer_rows))
        self.assertTrue(deployment_export.verify(
            out["evidence"]["package"])["ok"])

    def test_two_projects_keep_their_own_rules(self):
        out = self.package()
        package = Path(out["evidence"]["package"])
        self.assertEqual(
            (package / "projects/alpha/rules/worker.md").read_text(
                encoding="utf-8"), "# alpha worker\n")
        self.assertEqual(
            (package / "projects/beta/rules/worker.md").read_text(
                encoding="utf-8"), "# beta worker\n")
        self.assertFalse((package / "projects/beta/rules/nested/qa.md").exists(),
                         "alpha 的规则不得出现在 beta 目录下")

    def test_the_project_rows_name_their_spec_and_rules(self):
        out = self.package()
        projects = {p["key"]: p for p in self.manifest_of(out)["projects"]}
        for key in ("alpha", "beta"):
            self.assertEqual(projects[key]["spec"], f"projects/{key}/spec.json")
            self.assertEqual(projects[key]["rules"],
                             str(Path(self._tmp.name) / "wb" / "layers" / key))
            self.assertTrue(projects[key]["runtime_root"])
            self.assertIn("source_identity", projects[key])

    def test_a_project_row_without_a_layer_records_empty_rules(self):
        doc = json.loads((self.root / "allowlist.json").read_text(encoding="utf-8"))
        doc["projects"]["beta"].pop("rules_root")
        (self.root / "allowlist.json").write_text(json.dumps(doc), encoding="utf-8")
        out = self.package()
        projects = {p["key"]: p for p in self.manifest_of(out)["projects"]}
        self.assertEqual(projects["beta"]["rules"], "")
        self.assertFalse((Path(out["evidence"]["package"])
                          / "projects/beta/rules").exists())

    def test_config_only_carries_the_layer_but_no_runtime(self):
        out = self.package(mode="config_only")
        self.assertTrue(out["ok"], out["errors"])
        rels = self.rels(out)
        self.assertIn("projects/alpha/spec.json", rels)
        self.assertIn("projects/alpha/rules/worker.md", rels)
        self.assertFalse([r for r in rels if "/runtime/" in r], rels)
        projects = {p["key"]: p for p in self.manifest_of(out)["projects"]}
        self.assertTrue(projects["alpha"]["config_only"])
        self.assertEqual(projects["alpha"]["spec"], "projects/alpha/spec.json")
        self.assertTrue(projects["alpha"]["rules"])

    def test_a_missing_rules_directory_is_a_structured_refusal(self):
        import shutil

        shutil.rmtree(self.root / "layers" / "beta")
        out_dir = Path(self._tmp.name) / "out"
        out_dir.mkdir()
        out = self.package()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "project_layer")
        self.assertIn("beta", " ".join(out["errors"]))
        self.assertIn("rules_root", " ".join(out["errors"]))
        # Nothing survives: no package directory, no staging directory.
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_a_broken_project_entry_is_a_structured_refusal(self):
        doc = json.loads((self.root / "allowlist.json").read_text(encoding="utf-8"))
        doc["projects"]["alpha"]["cwd"] = "relative/path"
        (self.root / "allowlist.json").write_text(json.dumps(doc), encoding="utf-8")
        out_dir = Path(self._tmp.name) / "out"
        out_dir.mkdir()
        out = self.package()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "project_layer")
        self.assertEqual(list(out_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
