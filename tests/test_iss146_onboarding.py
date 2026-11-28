"""The shipped allowlist must refuse until the reader configures it (#146).

Before #146 ``config/allowlist.json`` named ``safkc-bot/super_agent_for_kimi_code``
with issue ``#1``. A fresh clone therefore claimed a project nobody configured,
and every run reported ``issues=1`` against a repository that was not the
reader's. The onboarding fix empties the project table, which turns the file
into a *valid* allowlist that permits nothing -- a shape worth pinning, because
"valid but empty" is exactly the case a reader cannot tell from a broken
install by looking at ``result: ok`` alone.

The second test pins the silent half: a local overlay naming a project is
dropped, not merged, when the tracked table does not define it. ``summary()``
reports no error in that case, so only ``check`` answers no.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent.allowlist import ProjectAllowlist

ROOT = Path(__file__).resolve().parent.parent


class ShippedAllowlistIsEmpty(unittest.TestCase):
    """The file we ship, read exactly as ``cli`` would read it."""

    def shipped(self) -> ProjectAllowlist:
        return ProjectAllowlist(ROOT / "config" / "allowlist.json")

    def test_the_shipped_table_names_no_repository(self):
        parsed = json.loads((ROOT / "config" / "allowlist.json").read_text("utf-8"))
        self.assertEqual(parsed["projects"], {},
                         "the shipped table must not name a repository")
        self.assertEqual(parsed["schema_version"], 1,
                         "it must stay a loadable document, not a bare {}")

    def test_it_is_valid_and_refuses_every_project(self):
        gate = self.shipped()
        summary = gate.summary()
        self.assertTrue(summary["valid"], summary["error"])
        self.assertEqual(list(gate.data["projects"]), [])
        ok, reason = gate.check("superagent", 1, "bus_inject")
        self.assertFalse(ok, "an empty table must refuse, not inherit a default")
        self.assertIn("not allowlisted", reason)


class OverlayCannotAddProjects(unittest.TestCase):
    """``merge_overlay`` narrows the tracked policy; it never extends it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps(
            {"schema_version": 1, "projects": {}}), encoding="utf-8")
        (self.root / "allowlist.local.json").write_text(
            json.dumps({"projects": {"demo": {"repo": "someone/else"}}}),
            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_overlay_naming_an_undefined_project_is_dropped(self):
        gate = ProjectAllowlist(self.allow, cache_path=self.root / "cache.json")
        self.assertEqual(list(gate.data["projects"]), [])
        self.assertEqual(gate.summary()["error"], "",
                         "described as an error would be easy to notice; it is not")
        self.assertTrue(gate.summary()["overlay_present"])
        self.assertFalse(gate.check("demo", 1, "collect")[0])


if __name__ == "__main__":
    unittest.main()
