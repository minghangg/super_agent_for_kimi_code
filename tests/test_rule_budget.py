"""P3-4: the warmup charters stay small, and the four layers stay four.

These are **structure** assertions only (the card forbids asserting rule wording):

* the four warmup roles read at most four files per project;
* ``session_contract.md`` and every role charter fit the 80-line budget;
* worker+QA together stay under 220 lines;
* no single charter exceeds 100 lines;
* no charter carries a private absolute path;
* no exact duplicate paragraph is shared between charters (a copy that drifts);
* the retired ``rules_init`` copy entry is gone.

Run: ``python -m pytest tests/test_rule_budget.py -q``
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHARTERS = ROOT / "rules" / "charters"

#: The four charters P3-4 slimmed. The other role files (supervisor, scout,
#: rotation, auditor, reviewer, steward, analyst, planner) are a separate batch:
#: their budgets are reported, not asserted here, so this test cannot go red for
#: a file this card did not touch.
SLIMMED = ("worker.md", "qa.md", "pm.md", "session_contract.md")
ROLE_CHARTERS = ("worker.md", "qa.md", "pm.md")
CONTRACT = "session_contract.md"

#: Budgets from the P3-4 card.
CONTRACT_MAX = 80
ROLE_MAX = 80
HARD_MAX = 100
WK_QA_MAX = 220

#: A private machine path in a shipped rule is a broken pointer for everyone
#: else. Match a drive letter or a POSIX home, not a relative ``rules/...`` ref.
PRIVATE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?![\\/])|/home/|/Users/")


def lines_of(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def paragraphs(text: str) -> set[str]:
    """Non-trivial paragraphs, normalised enough to catch a copy that drifted."""
    out = set()
    for block in re.split(r"\n\s*\n", text):
        clean = " ".join(block.split())
        if len(clean) >= 80 and not clean.startswith("#"):
            out.add(clean)
    return out


class Budgets(unittest.TestCase):
    def test_the_contract_fits_its_budget(self):
        self.assertLessEqual(lines_of(CHARTERS / CONTRACT), CONTRACT_MAX)

    def test_every_role_charter_fits_its_budget(self):
        over = {name: lines_of(CHARTERS / name)
                for name in ROLE_CHARTERS
                if lines_of(CHARTERS / name) > ROLE_MAX}
        self.assertEqual(over, {})

    def test_no_slimmed_charter_exceeds_the_hard_ceiling(self):
        over = {name: lines_of(CHARTERS / name) for name in SLIMMED
                if lines_of(CHARTERS / name) > HARD_MAX}
        self.assertEqual(over, {})

    def test_worker_and_qa_together_stay_under_220(self):
        total = lines_of(CHARTERS / "worker.md") + lines_of(CHARTERS / "qa.md")
        self.assertLessEqual(total, WK_QA_MAX)


class Layers(unittest.TestCase):
    def test_a_project_role_reads_at_most_four_files(self):
        from super_agent import charters

        for name in ("wk-p3-4-probe", "qa-p3-4-probe", "pm-p3-4-probe"):
            with self.subTest(name=name):
                files = [f for f in charters.charter_layers(name) if f]
                self.assertLessEqual(len(files), 4, files)

    def test_the_four_slots_are_still_contract_baseline_repo_project(self):
        from super_agent import charters

        layers = charters.charter_layers("wk-p3-4-probe")
        self.assertEqual(len(layers), 4)
        self.assertTrue(layers[0].endswith(CONTRACT))
        self.assertTrue(layers[1].endswith("worker.md"))


class NoPrivateOrDuplicatedText(unittest.TestCase):
    def test_no_slimmed_charter_carries_a_private_absolute_path(self):
        hits = {}
        for name in SLIMMED:
            found = PRIVATE_PATH.findall((CHARTERS / name).read_text(encoding="utf-8"))
            if found:
                hits[name] = found
        self.assertEqual(hits, {}, f"private paths in shipped charters: {hits}")

    def test_no_exact_paragraph_is_shared_between_the_slimmed_charters(self):
        seen: dict[str, str] = {}
        dupes = {}
        for name in sorted(SLIMMED):
            f = CHARTERS / name
            for para in paragraphs(f.read_text(encoding="utf-8")):
                if para in seen:
                    dupes.setdefault(f.name, []).append(seen[para])
                else:
                    seen[para] = f.name
        self.assertEqual(dupes, {}, f"duplicated paragraphs: {dupes}")


class RetiredCopyEntry(unittest.TestCase):
    def test_rules_init_is_gone(self):
        self.assertFalse((ROOT / "super_agent" / "rules_init.py").exists(),
                         "rules_init must not be a second effective layer")

    def test_no_module_imports_rules_init(self):
        hits = []
        for path in (ROOT / "super_agent").rglob("*.py"):
            if "rules_init" in path.read_text(encoding="utf-8"):
                hits.append(path.name)
        self.assertEqual(hits, [])

    def test_charters_do_not_point_at_rules_active(self):
        hits = [f.name for f in CHARTERS.glob("*.md")
                if "rules/active" in f.read_text(encoding="utf-8")]
        self.assertEqual(hits, [], "the active copy is no longer an effective layer")


if __name__ == "__main__":
    unittest.main()
