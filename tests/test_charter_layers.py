"""#191: the ordered layer list a session reads, and how far each role reads.

The properties pinned here:

* **positions are fixed.** ``[contract, baseline, workbench, project]`` --
  ``layers[1]`` is always the baseline and ``layers[2]`` always the workbench
  layer, whether or not the deployment configured one. A caller slicing the list
  must not have to branch on which layers are present;
* **the role decides the depth.** A worker/QA/AT/PM session reads four layers; a
  supervisor/scout/reviewer/auditor/planner/analyst session stops at three. That
  is the whole mechanism, and a test that only checked "a list came back" would
  pass for a broken one;
* **factory and legacy configurations see the same files.** ``charter.repo_root``
  defaults to ``charter.supplement_root``, so a deployment that declared only
  the old key reads exactly what it read before -- the issue's "behavior
  unchanged" requirement;
* **the warm-up wording allows pointer chains.** ``Do not use any other tool``
  forbade the chained read a layered rule tree needs; ``Do not run any command``
  stays because the warm-up is a read, not a run.

Every case builds its own roots. The real machine has a workbench whose charter
directory holds one role, so a test that read the ambient configuration would
answer a different question on every machine -- and would pass for the wrong
reason.

Run: ``python -m pytest tests/test_charter_layers.py -q``
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import agent_config, charters, dispatch_cli, warmup_text

#: One representative name per role, and how many layers it may read.
ROLE_CASES = (
    ("wk-191-layers", "worker.md", 4),
    ("qa-191-layers", "qa.md", 4),
    ("pm-191-layers", "pm.md", 4),
    ("at-191-layers", "analyst.md", 4),
    ("supervisor-191", "supervisor.md", 3),
    ("scout-191", "scout.md", 3),
    ("reviewer-191", "reviewer.md", 3),
    ("auditor-191", "auditor.md", 3),
    ("planner-191", "planner.md", 3),
    ("analyst-191", "analyst.md", 3),
)

FILLED_SLOTS = 4


class _LayeredTree(unittest.TestCase):
    """Four roots in a temp dir, each holding every role file named here."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.leaves = {leaf for _name, leaf, _n in ROLE_CASES}
        self.contract = self._fill("shipped", {"session_contract.md"})
        self.baseline = self._fill("baseline", self.leaves)
        self.repo = self._fill("repo", self.leaves)
        self.project = self._fill("project", self.leaves)
        self.project_cwd = self.root / "project_repo"
        (self.project_cwd / ".kimi" / "rules").mkdir(parents=True)

    def _fill(self, name: str, leaves: set[str]) -> Path:
        directory = self.root / name
        directory.mkdir(parents=True)
        for leaf in leaves:
            (directory / leaf).write_text(f"# {name}/{leaf}\n", encoding="utf-8")
        return directory

    def _patches(self, *, repo: str | None = None, project: str | None = None):
        """The four seams, so no case reads this machine's configuration."""
        return [
            mock.patch.object(agent_config, "get",
                              side_effect=self._get),
            mock.patch.object(charters, "baseline_root",
                              return_value=self.baseline),
            mock.patch.object(charters, "repo_root",
                              return_value=self.repo if repo is None else repo),
            mock.patch.object(charters, "project_root",
                              return_value=self.project if project is None else project),
        ]

    def _get(self, key, default=None, **_kw):
        if key == "charter.contract_file":
            return str(self.contract / "session_contract.md")
        return default


class LayerCount(_LayeredTree):
    """Requirement 1: six role classes, 3 or 4 layers, decided by role."""

    def test_the_two_role_tables_cover_every_charter(self):
        """The reverse table is a checkable claim, not documentation.

        ``REPO_BOUND`` exists to say "these roles do not read a project layer".
        Leaving it unread would let a new role charter ship with no decision
        about which set it belongs to, and the depth test below would pass by
        never asking (#191 QA P1-3).
        """
        shipped = {leaf for _name, leaf, _n in ROLE_CASES}
        decided = {f"{role}.md" for role in
                   charters.PROJECT_BOUND + charters.REPO_BOUND}
        self.assertEqual(shipped - decided, set(),
                         "every shipped role charter must be in one table")
        self.assertEqual(set(charters.PROJECT_BOUND) & set(charters.REPO_BOUND),
                         set(), "a role cannot read both depths")

    def test_every_role_reads_its_own_depth(self):
        with mock.patch.object(agent_config, "get", side_effect=self._get), \
                mock.patch.object(charters, "baseline_root",
                                  return_value=self.baseline), \
                mock.patch.object(charters, "repo_root",
                                  return_value=str(self.repo)), \
                mock.patch.object(charters, "project_root",
                                  return_value=str(self.project)):
            for name, leaf, expected in ROLE_CASES:
                with self.subTest(name=name):
                    layers = charters.charter_layers(name, str(self.project_cwd))
                    self.assertEqual(len(layers), FILLED_SLOTS,
                                     "the list is always four slots")
                    self.assertEqual(Path(layers[1]).name, leaf)
                    self.assertEqual(layers[:3], [str(self.contract / "session_contract.md"),
                                                  str(self.baseline / leaf),
                                                  str(self.repo / leaf)])
                    if expected == 4:
                        self.assertEqual(layers[3], str(self.project / leaf))
                    else:
                        self.assertEqual(layers[3], "",
                                         "repo-bound roles read no project layer")

    def test_a_repo_bound_role_reading_a_cwd_still_gets_no_project_layer(self):
        with mock.patch.object(charters, "baseline_root",
                               return_value=self.baseline), \
                mock.patch.object(charters, "repo_root",
                                  return_value=str(self.repo)), \
                mock.patch.object(charters, "project_root",
                                  return_value=str(self.project)):
            self.assertEqual(
                charters.charter_layers("scout-191", str(self.project_cwd))[3], "")

    def test_an_unknown_name_raises(self):
        with self.assertRaises(charters.CharterMissing):
            charters.charter_layers("unknown-role-x")

    def test_a_missing_baseline_raises(self):
        with mock.patch.object(charters, "baseline_root", return_value=self.root), \
                self.assertRaises(charters.CharterMissing):
            charters.charter_layers("wk-191-layers")


class Positions(_LayeredTree):
    """The slice a caller takes must always mean the same layer."""

    def test_slot_one_is_the_baseline_and_slot_zero_the_contract(self):
        with mock.patch.object(agent_config, "get", side_effect=self._get), \
                mock.patch.object(charters, "baseline_root",
                                  return_value=self.baseline), \
                mock.patch.object(charters, "repo_root", return_value=""):
            layers = charters.charter_layers("wk-191-layers")
        self.assertEqual(Path(layers[0]).name, "session_contract.md")
        self.assertEqual(Path(layers[1]).name, "worker.md")

    def test_an_unconfigured_workbench_layer_is_empty_not_absent(self):
        with mock.patch.object(charters, "baseline_root",
                               return_value=self.baseline), \
                mock.patch.object(charters, "repo_root", return_value=""):
            layers = charters.charter_layers("wk-191-layers")
        self.assertEqual(layers[2], "")
        self.assertEqual(len(layers), FILLED_SLOTS)

    def test_charter_files_is_that_slice(self):
        with mock.patch.object(charters, "baseline_root",
                               return_value=self.baseline), \
                mock.patch.object(charters, "repo_root",
                                  return_value=str(self.repo)):
            layers = charters.charter_layers("wk-191-layers")
            base, sup = charters.charter_files("wk-191-layers")
        self.assertEqual((base, sup), (layers[1], layers[2]))
        self.assertEqual(sup, str(self.repo / "worker.md"))


class Roots(_LayeredTree):
    """Where each layer is looked up, and what "not configured" means."""

    def test_repo_root_falls_back_to_the_supplement_root(self):
        """The old key keeps working: same directory, same file, no migration."""
        sup = str(self.repo)

        def _get(key, default=None, **_kw):
            return {"charter.repo_root": "",
                    "charter.supplement_root": sup}.get(key, default)

        with mock.patch.object(agent_config, "get", side_effect=_get):
            self.assertEqual(charters.repo_root(), sup)

    def test_repo_root_anchors_a_relative_value_off_the_workbench_not_the_cwd(self):
        anchor = self.root / "workbench"
        anchor.mkdir()

        def _get(key, default=None, **_kw):
            return "rules" if key == "charter.repo_root" else default

        with mock.patch.object(agent_config, "get", side_effect=_get), \
                mock.patch.object(agent_config, "anchor", return_value=anchor):
            self.assertEqual(charters.repo_root(), str(anchor / "rules"))

    def test_a_declared_root_without_the_role_file_is_not_an_error(self):
        empty = self.root / "empty"
        empty.mkdir()
        with mock.patch.object(charters, "baseline_root",
                               return_value=self.baseline), \
                mock.patch.object(charters, "repo_root", return_value=str(empty)):
            self.assertEqual(charters.charter_layers("wk-191-layers")[2], "")

    def test_the_project_layer_is_derived_from_the_project_cwd(self):
        rules = self.project_cwd / ".kimi" / "rules"
        (rules / "worker.md").write_text("# project\n", encoding="utf-8")

        def _get(key, default=None, **_kw):
            return "" if key == "charter.project_root" else default

        with mock.patch.object(agent_config, "get", side_effect=_get):
            self.assertEqual(charters.project_root(str(self.project_cwd)),
                             str(rules.resolve()))

    def test_a_project_without_the_directory_gets_no_layer(self):
        bare = self.root / "bare"
        bare.mkdir()

        def _get(key, default=None, **_kw):
            return "" if key == "charter.project_root" else default

        with mock.patch.object(agent_config, "get", side_effect=_get):
            self.assertEqual(charters.project_root(str(bare)), "")

    def test_an_explicit_project_root_overrides_the_derivation(self):
        def _get(key, default=None, **_kw):
            return str(self.project) if key == "charter.project_root" else default

        with mock.patch.object(agent_config, "get", side_effect=_get), \
                mock.patch.object(agent_config, "anchor",
                                  return_value=self.root):
            self.assertEqual(charters.project_root(str(self.project_cwd)),
                             str(self.project))


class FactoryConfig(_LayeredTree):
    """Requirement 3: with both new keys empty, the file count does not change."""

    def test_the_factory_configuration_reads_contract_and_baseline_only(self):
        with mock.patch.object(agent_config, "get", side_effect=self._get), \
                mock.patch.object(charters, "baseline_root",
                                  return_value=self.baseline), \
                mock.patch.object(charters, "repo_root", return_value=""), \
                mock.patch.object(charters, "project_root", return_value=""):
            files = [f for f in charters.charter_layers("wk-191-layers",
                                                        str(self.project_cwd)) if f]
        self.assertEqual(len(files), 2, files)
        self.assertEqual({Path(f).name for f in files},
                         {"session_contract.md", "worker.md"})


class WarmupWording(_LayeredTree):
    """Requirement 4: pointer chains allowed, commands still forbidden."""

    def _text(self):
        with mock.patch.object(agent_config, "get", side_effect=self._get), \
                mock.patch.object(charters, "baseline_root",
                                  return_value=self.baseline), \
                mock.patch.object(charters, "repo_root",
                                  return_value=str(self.repo)), \
                mock.patch.object(charters, "project_root",
                                  return_value=str(self.project)):
            layers = charters.charter_layers("wk-191-layers", str(self.project_cwd))
        return dispatch_cli.warmup_prompt(files=layers)

    def test_the_new_sentence_authorises_following_pointers(self):
        self.assertIn("These files may point to further files; read those too "
                      "before replying.", self._text())

    def test_the_blanket_tool_ban_is_gone(self):
        self.assertNotIn("Do not use any other tool", self._text())

    def test_commands_are_still_forbidden(self):
        self.assertIn("Do not run any command.", self._text())

    def test_every_layer_of_the_list_is_named(self):
        text = self._text()
        for leaf in ("session_contract.md", "worker.md"):
            self.assertIn(leaf, text)
        self.assertIn(str(self.repo).replace(os.sep, "/"), text)
        self.assertIn(str(self.project).replace(os.sep, "/"), text)

    def test_the_key_name_is_still_appended(self):
        text = dispatch_cli.warmup_prompt(name="wk-191-layers", files=[self._text()])
        self.assertIn("你的会话键名：wk-191-layers", text)


class WarmupFiles(_LayeredTree):
    """Requirement 5: ``files`` is additive; the old signature still works."""

    def _write(self, name: str) -> str:
        path = self.root / name
        path.write_text("# x\n", encoding="utf-8")
        return str(path)

    def test_a_files_list_lists_every_layer_in_order(self):
        first, second = self._write("a.md"), self._write("b.md")
        text = dispatch_cli.warmup_prompt(files=[first, second])
        positions = [text.index(first.replace(os.sep, "/")),
                     text.index(second.replace(os.sep, "/"))]
        self.assertEqual(positions, sorted(positions), "order is preserved")

    def test_empty_slots_are_skipped(self):
        one = self._write("worker.md")
        text = dispatch_cli.warmup_prompt(files=["", one, "", ""])
        self.assertIn(f"Read {one.replace(os.sep, '/')} with the Read tool.", text)
        self.assertNotIn(", ", text)

    def test_the_three_argument_signature_is_unchanged(self):
        base = self._write("worker.md")
        text = dispatch_cli.warmup_prompt(base, "wk-191-layers", "")
        self.assertIn(base.replace(os.sep, "/"), text)
        self.assertIn("Do not run any command.", text)

    def test_no_files_falls_back_to_the_ping(self):
        text = dispatch_cli.warmup_prompt(files=["", "", "", ""])
        self.assertEqual(text, warmup_text.WARMUP_PROMPT)


if __name__ == "__main__":
    unittest.main()
