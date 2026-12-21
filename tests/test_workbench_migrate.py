"""The migration tool: copy without touching the source, and prove it by hash.

The two defects this file exists for were found by hand, after the fact:

* the **root** config files were never copied (the copy walked directories);
* **credentials** were dropped by the "older than 30 days" rule, because an old
  mtime is not an expiry date for a key.

Both looked like success. These cases pin the behaviour that makes them
impossible.

Run: ``python -m pytest tests/test_workbench_migrate.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import workbench_migrate as wm  # noqa: E402


class _Bench(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="migrate_")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "oldbench"
        self.dst = self.base / "newbench"
        self.src.mkdir()
        (self.src / "data").mkdir()
        self.dst.mkdir()

    def write(self, rel: str, text: str = "x", *, age_days: float = 0,
              where: Path | None = None) -> Path:
        path = (where or self.src) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if age_days:
            stamp = time.time() - age_days * 86400
            os.utime(path, (stamp, stamp))
        return path

    def run_tool(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = wm.main(["--source", str(self.src), "--target", str(self.dst),
                            *extra])
        return code, out.getvalue()


class NecessaryFilesAreNotFiltered(unittest.TestCase):
    """Retention is for history. Credentials and config have no expiry date."""

    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_an_old_credential_still_copies(self):
        self._bench.write("auth/demo-org/id_ed25519", "PRIVATE KEY", age_days=400)
        self._bench.run_tool()
        self.assertTrue((self._bench.dst / "auth/demo-org/id_ed25519").is_file(),
                        "an old credential was dropped by the day policy")

    def test_an_old_config_still_copies(self):
        self._bench.write("config/agent.json", '{"a": 1}', age_days=400)
        self._bench.run_tool()
        self.assertTrue((self._bench.dst / "config/agent.json").is_file())

    def test_a_root_config_file_is_copied(self):
        """The first attempt walked directories and missed the top-level files."""
        self._bench.write("allowlist.json", '{"schema_version": 1}', age_days=400)
        self._bench.write("engine.json", "{}", age_days=400)
        self._bench.run_tool()
        self.assertTrue((self._bench.dst / "allowlist.json").is_file())
        self.assertTrue((self._bench.dst / "engine.json").is_file())


class HistoryIsFiltered(unittest.TestCase):
    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_an_old_handoff_note_stays_behind(self):
        self._bench.write("handoff/old.md", "note", age_days=90)
        self._bench.write("handoff/new.md", "note", age_days=1)
        self._bench.run_tool()
        self.assertFalse((self._bench.dst / "handoff/old.md").exists())
        self.assertTrue((self._bench.dst / "handoff/new.md").is_file())

    def test_a_large_artifact_gets_the_short_window(self):
        big = "x" * (wm.ARTIFACT_BYTES + 10)
        self._bench.write("data/big.bin", big, age_days=10)
        self._bench.write("data/small.txt", "y", age_days=10)
        self._bench.run_tool()
        self.assertFalse((self._bench.dst / "data/big.bin").exists(),
                         "an artifact older than the artifact window was copied")
        self.assertTrue((self._bench.dst / "data/small.txt").is_file())

    def test_the_evidence_archive_is_never_copied(self):
        self._bench.write("data/legal_state_20261127/x.json", "{}")
        self._bench.run_tool()
        self.assertFalse((self._bench.dst / "data/legal_state_20261127/x.json").exists())


class PathsAreRewritten(unittest.TestCase):
    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_the_copied_config_points_at_the_new_root(self):
        old = str(self._bench.src.resolve()).replace("\\", "/")
        doc = {"engine": {"workbench_root": old},
               "paths": {"state_dir": old + "/data"},
               "github": {"projects_file": old + "/config/projects.json"}}
        self._bench.write("config/agent.json", json.dumps(doc))
        self._bench.run_tool()
        got = json.loads((self._bench.dst / "config/agent.json").read_text(
            encoding="utf-8"))
        self.assertTrue(got["engine"]["workbench_root"].endswith("newbench"))
        self.assertIn("newbench", got["paths"]["state_dir"])
        self.assertIn("newbench", got["github"]["projects_file"])

    def test_the_pre_migration_copy_is_kept_once(self):
        old = str(self._bench.src.resolve()).replace("\\", "/")
        self._bench.write("config/agent.json",
                          json.dumps({"engine": {"workbench_root": old}}))
        self._bench.run_tool()
        self._bench.run_tool()      # a second run must not overwrite the original
        backup = self._bench.dst / "config/agent.json.before-migration"
        self.assertTrue(backup.is_file())
        self.assertIn("oldbench", backup.read_text(encoding="utf-8"))


class TheSourceIsNeverWritten(unittest.TestCase):
    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_no_source_mtime_moves(self):
        self._bench.write("config/agent.json",
                          json.dumps({"engine": {"workbench_root": "x"}}))
        self._bench.write("data/index.json", "{}")
        before = wm._source_mtimes(self._bench.src)
        self._bench.run_tool()
        self.assertEqual(wm._source_mtimes(self._bench.src), before)

    def test_the_same_directory_is_refused(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = wm.main(["--source", str(self._bench.src),
                            "--target", str(self._bench.src)])
        self.assertEqual(code, 2)
        self.assertIn("same directory", out.getvalue())


class VerifyDecidesSuccess(unittest.TestCase):
    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_a_faithful_copy_verifies(self):
        for rel in ("data/index.json", "data/cursor.json", "allowlist.json"):
            self._bench.write(rel, "{}")
        self._bench.run_tool()
        report = wm.verify(self._bench.src, self._bench.dst)
        self.assertTrue(report["ok"], report)

    def test_a_diverged_file_fails_the_run(self):
        self._bench.write("data/index.json", '{"a": 1}')
        self._bench.run_tool()
        (self._bench.src / "data/index.json").write_text('{"a": 2}', encoding="utf-8")
        report = wm.verify(self._bench.src, self._bench.dst)
        self.assertFalse(report["ok"])
        differing = [r["path"] for r in report["rows"]
                     if r["source"] and not r["same"]]
        self.assertEqual(differing, ["data/index.json"])

    def test_verify_only_writes_nothing(self):
        self._bench.write("data/index.json", "{}")
        before = sorted(p.name for p in self._bench.dst.iterdir())
        code, _ = self._bench.run_tool("--verify-only")
        self.assertNotEqual(code, 0)
        self.assertEqual(sorted(p.name for p in self._bench.dst.iterdir()), before)


class PostcheckComparesFactsNotBytes(unittest.TestCase):
    """A hash says the copy is faithful; these say it is the same deployment.

    The facts a workbench is *for*: who exists, what is in flight, where the
    cursor is, which rules answer. Copying bytes without them is what makes a
    "restored" root serve the wrong queue.
    """

    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()
        index = {"version": 1, "meta": {}, "issues": {},
                 "assignments": {"a1": {"status": "working"},
                                 "a2": {"status": "completed"}},
                 "requirements": {"213": {"hash": "h"}}}
        self._bench.write("data/index.json", json.dumps(index))
        self._bench.write("data/sessions.json", json.dumps({"pm-x": {"id": "s1"}}))
        self._bench.write("data/issue_sessions.json", json.dumps({"t#1": {}}))
        self._bench.write("data/cursor.json", json.dumps({"issues": {"1": {"seen": 1}}}))
        self._bench.write("data/outbox_state.json", json.dumps({"actions": {}}))
        self._bench.write("config/agent.json", json.dumps({"charter": {}}))
        self._bench.write("engine.json", json.dumps({"github": {"repo": "o/r"}}))

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_a_faithful_copy_passes_every_check(self):
        self._bench.run_tool()
        report = wm.postcheck(self._bench.src, self._bench.dst)
        self.assertTrue(report["ok"], report["failed"])

    def test_a_lost_assignment_is_caught(self):
        self._bench.run_tool()
        target = self._bench.dst / "data/index.json"
        doc = json.loads(target.read_text(encoding="utf-8"))
        del doc["assignments"]["a1"]
        target.write_text(json.dumps(doc), encoding="utf-8")
        report = wm.postcheck(self._bench.src, self._bench.dst)
        self.assertIn("assignments count", report["failed"])

    def test_a_changed_status_is_caught(self):
        self._bench.run_tool()
        target = self._bench.dst / "data/index.json"
        doc = json.loads(target.read_text(encoding="utf-8"))
        doc["assignments"]["a1"]["status"] = "completed"
        target.write_text(json.dumps(doc), encoding="utf-8")
        report = wm.postcheck(self._bench.src, self._bench.dst)
        self.assertIn("assignments by status", report["failed"])

    def test_a_moved_cursor_is_caught(self):
        self._bench.run_tool()
        target = self._bench.dst / "data/cursor.json"
        target.write_text(json.dumps({"issues": {}}), encoding="utf-8")
        report = wm.postcheck(self._bench.src, self._bench.dst)
        self.assertIn("source cursor", report["failed"])

    def test_a_rules_root_outside_the_target_is_caught(self):
        self._bench.run_tool()
        cfg = {"charter": {"supplement_root": "/somewhere/else/charters"}}
        (self._bench.dst / "config/agent.json").write_text(
            json.dumps(cfg), encoding="utf-8")
        report = wm.postcheck(self._bench.src, self._bench.dst)
        self.assertIn("rules root inside target", report["failed"])

    def test_the_cli_reports_it_and_fails_the_run(self):
        self._bench.run_tool()
        target = self._bench.dst / "data/index.json"
        doc = json.loads(target.read_text(encoding="utf-8"))
        doc["assignments"] = {}
        target.write_text(json.dumps(doc), encoding="utf-8")
        code, out = self._bench.run_tool("--verify-only", "--postcheck")
        self.assertEqual(code, 1)
        self.assertIn("assignments count", out)


class PathRewritingIsCaseInsensitive(unittest.TestCase):
    """A drive letter is spelled ``D:`` by resolve() and ``d:`` by a config.

    Measured during the real migration: the tool rewrote only 2 of 11 paths,
    because ``startswith`` compared ``D:/…/new_workbench`` against
    ``d:/…/new_workbench`` and matched nothing. ``doctor`` then read the OLD
    ``engine_state`` — the quietest way for a migration to "succeed" and serve
    the wrong data.
    """

    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_a_lowercase_drive_still_gets_rewritten(self):
        old = str(self._bench.src.resolve()).replace("\\", "/")
        lowered = old[0].lower() + old[1:] if old[1:2] == ":" else old
        doc = {"engine": {"workbench_root": lowered},
               "paths": {"state_dir": lowered + "/data"}}
        self._bench.write("config/agent.json", json.dumps(doc))
        self._bench.run_tool()
        got = json.loads((self._bench.dst / "config" / "agent.json").read_text(
            encoding="utf-8"))
        self.assertIn("newbench", got["engine"]["workbench_root"].lower(),
                      "a lowercase drive was left pointing at the old root")
        self.assertIn("newbench", got["paths"]["state_dir"].lower())

    def test_every_absolute_path_is_rewritten(self):
        old = str(self._bench.src.resolve()).replace("\\", "/")
        doc = {"engine": {"workbench_root": old},
               "paths": {"state_dir": old + "/data",
                         "engine_state_dir": old + "/data"},
               "charter": {"supplement_root": old + "/config/charters"},
               "models": {"profiles_file": old + "/config/profiles.json"}}
        self._bench.write("config/agent.json", json.dumps(doc))
        self._bench.run_tool()
        text = (self._bench.dst / "config" / "agent.json").read_text(encoding="utf-8")
        self.assertNotIn("oldbench", text,
                         f"a path still names the old root: {text}")


class ScriptsAreRewrittenToo(unittest.TestCase):
    """A copied script must not keep pointing at the old root.

    Measured 2026-12-10: four ``.sh`` files came across with 30 references to
    the old workbench. The old root is kept for rollback, so those paths all
    existed and the scripts did not fail — they silently started the OLD engine
    against the OLD data. A copy that reports success while leaving that in the
    tree is worse than one that fails.
    """

    def setUp(self) -> None:
        self._bench = _Bench()
        self._bench.setUp()

    def tearDown(self) -> None:
        self._bench.tearDown()

    def test_a_shell_script_loses_the_old_root(self):
        script = self._bench.src / "scripts" / "start.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        lines = ["ROOT=x",
                 'CFG="$ROOT/oldbench/config/agent.json"',
                 'ARGS=(--state-dir "$ROOT/oldbench/data")']
        script.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
        self._bench.run_tool()
        got = (self._bench.dst / "scripts" / "start.sh").read_text(encoding="utf-8")
        self.assertNotIn("oldbench", got, got)
        self.assertIn("newbench", got)

    def test_a_powershell_script_is_covered(self):
        script = self._bench.src / "scripts" / "start.ps1"
        script.parent.mkdir(parents=True, exist_ok=True)
        old = str(self._bench.src.resolve()).replace(chr(92), "/")
        script.write_text(chr(36) + 'wb = "' + old + '"' + chr(10), encoding="utf-8")
        self._bench.run_tool()
        got = (self._bench.dst / "scripts" / "start.ps1").read_text(encoding="utf-8")
        self.assertNotIn("oldbench", got)

    def test_an_absolute_old_root_becomes_the_target(self):
        script = self._bench.src / "scripts" / "s.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        old = str(self._bench.src.resolve()).replace("\\", "/")
        script.write_text(f'CFG="{old}/config/agent.json"' + chr(10),
                          encoding="utf-8")
        self._bench.run_tool()
        got = (self._bench.dst / "scripts" / "s.sh").read_text(encoding="utf-8")
        self.assertIn("newbench", got.lower())

    def test_the_manifest_reports_what_it_changed(self):
        script = self._bench.src / "scripts" / "s.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("$ROOT/oldbench/data" + chr(10), encoding="utf-8")
        self._bench.run_tool()
        import json as _json
        manifest = _json.loads((self._bench.dst / "MIGRATION_MANIFEST.json").read_text(
            encoding="utf-8"))
        self.assertTrue(manifest.get("scripts_rewritten"), manifest)


if __name__ == "__main__":
    unittest.main()
