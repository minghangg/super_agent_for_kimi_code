"""Three directories, three questions: execution, identity, rules (P3-2).

Why this file exists
--------------------
``charter_layers`` answered "which project rules does this session read" from
one value: the directory the process ran in. That was right for a worker (its
directory *is* the project) and wrong for every other project-bound role -- a QA
created in the shared session root derived no project layer at all, and looked
identical to a QA whose project configured none.

``charter_layers`` now takes an optional ``spec``: ``cwd`` decides where the
process runs, ``spec.rules_root`` decides the project layer, ``spec.key`` the
identity. The case that matters most is the counter-example: **A's QA sitting in
B's directory must still read A's rules.**

Run: ``python -m pytest tests/test_project_layers.py -q``
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from super_agent import charters
from super_agent.project_spec import ProjectSpec


class Fixture(unittest.TestCase):
    """Two projects with different rule files, plus a shared session root."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.a_rules = self.root / "a" / ".kimi" / "rules"
        self.b_rules = self.root / "b" / ".kimi" / "rules"
        self.session_root = self.root / "sessions"
        for path in (self.a_rules, self.b_rules, self.session_root):
            path.mkdir(parents=True)
        self._write(self.a_rules, "A")
        self._write(self.b_rules, "B")

    @staticmethod
    def _write(directory: Path, marker: str) -> None:
        for leaf in ("worker.md", "qa.md", "pm.md", "analyst.md"):
            (directory / leaf).write_text(f"{marker} {leaf}\n", encoding="utf-8")

    def spec(self, key: str, rules: Path, cwd: Path | None = None) -> ProjectSpec:
        return ProjectSpec(key=key, repo=f"owner/{key}", cwd=cwd or rules.parent.parent,
                           rules_root=rules)

    def layer_text(self, layers) -> str:
        return (Path(layers[3]).read_text(encoding="utf-8") if layers[3] else "")


class TheProjectLayerComesFromTheSpec(Fixture):
    """Execution directory and project identity are separate facts."""

    def test_a_qa_in_the_session_root_reads_its_own_project_rules(self):
        layers = charters.charter_layers(
            "qa-a", str(self.session_root), spec=self.spec("a", self.a_rules))
        self.assertTrue(layers[3], f"项目层为空：{layers}")
        self.assertIn("A qa.md", self.layer_text(layers))

    def test_the_counter_example_qas_cwd_does_not_change_its_spec(self):
        """A's QA created inside B's directory must still read A's rules."""
        layers = charters.charter_layers(
            "qa-a", str(self.b_rules.parent.parent), spec=self.spec("a", self.a_rules))
        self.assertIn("A qa.md", self.layer_text(layers))
        self.assertNotIn("B qa.md", self.layer_text(layers))

    def test_a_worker_in_the_project_reads_the_same_project_layer(self):
        layers = charters.charter_layers(
            "wk-a-1", str(self.root / "a"), spec=self.spec("a", self.a_rules))
        self.assertIn("A worker.md", self.layer_text(layers))

    def test_a_pm_reads_its_project_and_not_the_other_one(self):
        layers = charters.charter_layers(
            "pm-a", str(self.session_root), spec=self.spec("a", self.a_rules))
        self.assertIn("A pm.md", self.layer_text(layers))
        self.assertNotIn("B", self.layer_text(layers))

    def test_a_spec_without_rules_answers_no_project_layer(self):
        """ "This project declared no rules" must not fall back to ``cwd``."""
        spec = ProjectSpec(key="a", repo="owner/a", cwd=self.root / "a", rules_root=None)
        layers = charters.charter_layers(
            "qa-a", str(self.a_rules.parent.parent), spec=spec)
        self.assertEqual(layers[3], "")


class RepoBoundRolesNeverReadAProjectLayer(Fixture):
    """SR/scout belong to the deployment, not to a project."""

    def test_a_supervisor_gets_no_project_layer_even_with_a_spec(self):
        layers = charters.charter_layers(
            "supervisor", str(self.session_root), spec=self.spec("a", self.a_rules))
        self.assertEqual(layers[3], "")

    def test_a_scout_gets_no_project_layer(self):
        layers = charters.charter_layers(
            "scout-a", str(self.session_root), spec=self.spec("a", self.a_rules))
        self.assertEqual(layers[3], "")


class TheOldCallStillWorks(Fixture):
    """A caller that passes no spec keeps the pre-P3-2 derivation."""

    def test_cwd_still_derives_the_project_layer(self):
        layers = charters.charter_layers("qa-a", str(self.root / "a"))
        self.assertTrue(layers[3])
        self.assertIn("A qa.md", self.layer_text(layers))

    def test_a_cwd_without_dot_kimi_answers_no_layer(self):
        plain = self.root / "plain"
        plain.mkdir()
        layers = charters.charter_layers("qa-a", str(plain))
        self.assertEqual(layers[3], "")


if __name__ == "__main__":
    unittest.main()
