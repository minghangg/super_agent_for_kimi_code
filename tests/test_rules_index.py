"""#197: `rules/rules_index.md` coverage, and the guard against wording assertions.

Two properties, both mechanism-level:

* **the index covers the rule tree.** Every shipped rule file is registered, and
  every path the index names still exists. A registry that drifts from the tree
  is worse than none: it answers "registered" for a file that moved and says
  nothing about the one that is new.
* **no test asserts rule *wording*.** Policy is `session_contract.md` §9
  (user 2026-12-03): tests may assert a rule's *mechanism* -- the file exists,
  it loads, the layer count is right, a pointer resolves -- and never its
  sentence. The scanner lives in `rules_wording_scan.py`; the cases below prove
  it fires on each spelling and stays quiet on legitimate ones.

Run: ``python -m pytest tests/test_rules_index.py -q``
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "rules"
INDEX = RULES / "rules_index.md"
TESTS = ROOT / "tests"

#: The guard reads this file too, and it necessarily contains rule *examples*.
#: Excluded by path, not by name pattern, so a rename cannot silently widen it.
SELF = Path(__file__).resolve()

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules_wording_scan import wording_assertions


class Coverage(unittest.TestCase):
    """Requirement 1: the index and the tree agree, in both directions."""

    def test_the_index_exists_and_is_markdown(self):
        self.assertTrue(INDEX.is_file(), INDEX)
        self.assertGreater(INDEX.stat().st_size, 1000,
                           "an index this small cannot cover 17 rule files")

    def test_every_shipped_rule_file_is_registered(self):
        text = INDEX.read_text(encoding="utf-8")
        files = sorted(p for p in (RULES / "charters").rglob("*.md"))
        files += sorted(p for p in (RULES / "shared").rglob("*.md"))
        self.assertGreaterEqual(len(files), 17, "the rule tree shrank unexpectedly")
        missing = [p.relative_to(ROOT).as_posix() for p in files
                   if p.relative_to(ROOT).as_posix() not in text]
        self.assertEqual(missing, [], f"规则文件未登记进 rules_index.md：{missing}")

    def test_the_index_names_no_file_that_is_gone(self):
        """Counter-example to "just add lines": a stale row is a wrong answer."""
        text = INDEX.read_text(encoding="utf-8")
        named = set(re.findall(r"rules/(?:charters|shared)/[\w./-]+\.md", text))
        # Only paths that are meant to resolve; the candidates pool is excluded
        # by scope and never appears in a rule-tree row.
        stale = [p for p in sorted(named) if not (ROOT / p).is_file()]
        self.assertEqual(stale, [], f"索引指向不存在的文件：{stale}")

    def test_the_candidates_pool_is_out_of_scope(self):
        """#197 §边界: the pool is neither covered nor edited here."""
        text = INDEX.read_text(encoding="utf-8")
        rows = [ln for ln in text.splitlines()
                if ln.startswith("|") and "candidates/" in ln]
        self.assertEqual(rows, [], "备选池不在本索引覆盖范围，不应有逐条登记行")


class Guard(unittest.TestCase):
    """Requirement 4: the scan that stops new wording assertions landing."""

    def test_no_test_asserts_rule_file_wording(self):
        offenders = {}
        for path in sorted(TESTS.glob("*.py")):
            if path.resolve() == SELF:
                continue
            hits = wording_assertions(path.read_text(encoding="utf-8"),
                                      filename=str(path))
            if hits:
                offenders[path.name] = hits
        self.assertEqual(
            offenders, {},
            "这些断言把规则措辞冻进了测试。政策见 rules/rules_index.md §5 "
            f"与 session_contract.md §9；改成机制断言（存在/可加载/结构）：{offenders}")

    def test_the_guard_fires_on_a_composed_path(self):
        """``ROOT / "rules" / "charters"``: whitespace between quote and slash.

        A single ``"rules/`` pattern misses this spelling, because the path is
        composed from parts rather than written as one string. It was the first
        real gap in this guard.
        """
        source = (
            'from pathlib import Path\n'
            'ROOT = Path(__file__).resolve().parent.parent\n'
            'DIR = ROOT / "rules" / "charters"\n'
            'def test_x(self):\n'
            '    text = (DIR / "worker.md").read_text(encoding="utf-8")\n'
            '    self.assertIn("交付必须 git commit 到本地", text)\n'
        )
        hits = wording_assertions(source)
        self.assertEqual(len(hits), 1, hits)
        self.assertIn("git commit", hits[0][1])

    def test_the_guard_fires_on_an_inline_read(self):
        """The spelling with no intermediate variable -- the easiest one to miss.

        ``assertIn(lit, f.read_text())`` reads the rule file inside the
        assertion. A check that only inspects variable names sees nothing here,
        which was a real gap found while writing this file's own counter-example.
        """
        source = (
            'from pathlib import Path\n'
            'ROOT = Path(__file__).resolve().parent.parent\n'
            'def test_w(self):\n'
            '    f = ROOT / "rules" / "charters" / "worker.md"\n'
            '    self.assertIn("工人必须先接单再开发", f.read_text(encoding="utf-8"))\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_a_literal_path_read(self):
        """The most direct spelling: the path is written inside the assertion.

        No variable, no helper -- just ``Path("rules/...").read_text()``. It is
        the first thing someone writing a wording assertion would type, so the
        guard missing it would make the whole check theatre.
        """
        source = (
            'from pathlib import Path\n'
            'def test_y(self):\n'
            '    self.assertIn("工人必须先接单再开发",\n'
            '                  Path("rules/charters/qa.md").read_text(encoding="utf-8"))\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_through_a_local_helper(self):
        """The real shape: a ``_prose()`` helper is how the old tests did it."""
        source = (
            'from pathlib import Path\n'
            'ROOT = Path(__file__).resolve().parent.parent\n'
            'DIR = ROOT / "rules" / "charters"\n'
            'def _prose(path):\n'
            '    return path.read_text(encoding="utf-8")\n'
            'def test_x(self):\n'
            '    body = _prose(DIR / "worker.md")\n'
            '    self.assertIn("工人必须先接单再开发", body)\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_a_bare_assert(self):
        """The repo's dominant style (QA #197 P1-B): no ``self.``, no method.

        ``test_full_suite_guard.py`` writes 13 assertions this way. A guard that
        only knows ``assertIn``/``assertEqual`` cannot see any of them, so a new
        wording assertion in the house style would pass silently.
        """
        source = (
            'from pathlib import Path\n'
            'def test_x():\n'
            '    text = Path("rules/charters/qa.md").read_text(encoding="utf-8")\n'
            '    assert "退回必须附 fix packet" in text\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_a_bare_assert_with_an_inline_read(self):
        source = (
            'from pathlib import Path\n'
            'def test_x():\n'
            '    assert "退回必须附 fix packet" in '
            'Path("rules/charters/qa.md").read_text(encoding="utf-8")\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_open_read(self):
        """``with open(p) as f: t = f.read()`` -- the handle carries the taint.

        ``f`` is a plain local name, so the rule path is two steps back. Tracking
        only ``read_text`` misses every test written with ``open``.
        """
        source = (
            'def test_x():\n'
            '    with open("rules/charters/qa.md", encoding="utf-8") as f:\n'
            '        text = f.read()\n'
            '    assert "退回必须附 fix packet" in text\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_assert_true_with_re_search(self):
        """``assertTrue(re.search(lit, text))``: one argument, one call down.

        The comparison lives inside ``re.search``, so there is no ``Compare``
        node at the assertion level. Gating the unwrap on two arguments skipped
        this form entirely (QA #197 P1-B).
        """
        source = (
            'from pathlib import Path\n'
            'def test_x(self):\n'
            '    text = Path("rules/charters/qa.md").read_text(encoding="utf-8")\n'
            '    self.assertTrue(re.search("退回必须附 fix packet", text))\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_fires_on_a_loop_variable_needle(self):
        """``for bad in ("…",): assertNotIn(bad, text)``: the needle is indirect.

        The literal binds to a loop variable, and ``assertNotIn`` is a call, not
        a comparison -- both facts have to be handled or the form is invisible.
        """
        source = (
            'from pathlib import Path\n'
            'def test_x(self):\n'
            '    text = Path("rules/charters/qa.md").read_text(encoding="utf-8")\n'
            '    for bad in ("退回必须附 fix packet",):\n'
            '        self.assertNotIn(bad, text)\n'
        )
        self.assertEqual(len(wording_assertions(source)), 1)

    def test_the_guard_ignores_protocol_tokens_against_engine_output(self):
        """The other counter-example: quoting a marker in a rule is not a defect.

        ``qa.md`` shows ``[QA] 结论：通过 <!-- fix_needed: false -->`` as an
        example. A test asserting that string against ``markers.parse_review``
        output is checking the parser, so it must stay green.
        """
        source = (
            'def test_x(self):\n'
            '    out = markers.parse_review("通过 <!-- fix_needed: false -->")\n'
            '    self.assertEqual(out["fix_matched"], "fix_needed: false")\n'
        )
        self.assertEqual(wording_assertions(source), [])

    def test_the_guard_ignores_path_constants(self):
        source = (
            'class T(unittest.TestCase):\n'
            '    def test_x(self):\n'
            '        self.assertEqual(\n'
            '            unresolved_refs("见 `rules/shared/rules/gone.md`。"),\n'
            '            ["rules/shared/rules/gone.md"])\n'
        )
        self.assertEqual(wording_assertions(source), [])

    def test_the_guard_fires_on_a_slash_bearing_sentence(self):
        """A rule sentence that happens to carry a slash is still a sentence.

        ``qa.md:3`` reads ``指定 requirement revision/hash 的方案或实现``. Copying
        it verbatim -- the whole point of a wording assertion -- brings the slash
        along. Treating every separator-bearing string as a path exempted 19% of
        the rule body from the guard (QA #197 P1-C).
        """
        source = (
            'from pathlib import Path\n'
            'def test_t():\n'
            '    text = Path("rules/charters/qa.md").read_text()\n'
            '    assert "指定 requirement revision/hash 的方案或实现" in text\n'
        )
        hits = wording_assertions(source)
        self.assertEqual(len(hits), 1, hits)
        self.assertIn("revision/hash", hits[0][1])

    def test_the_guard_still_ignores_a_bare_path_token(self):
        """Counter-example to the fix above: widening must not catch paths.

        ``rules/shared/rules/x.md`` is one token with a separator, no space and
        no CJK. That is what "path, not prose" has to keep meaning.
        """
        source = (
            'from pathlib import Path\n'
            'def test_t():\n'
            '    text = Path("rules/charters/qa.md").read_text()\n'
            '    assert "rules/shared/rules/x.md" in text\n'
        )
        self.assertEqual(wording_assertions(source), [])

    def test_the_scan_actually_reaches_the_test_tree(self):
        """Counter-example: an empty corpus passes the scan for free."""
        scanned = [p for p in TESTS.glob("*.py") if p.resolve() != SELF]
        self.assertGreater(len(scanned), 100, "扫描面过窄，守卫等于没有")


class PolicyPointer(unittest.TestCase):
    """Requirement 3: the maintenance hook is recorded where workers read it."""

    def test_session_contract_points_at_the_index(self):
        text = (RULES / "charters" / "session_contract.md").read_text(encoding="utf-8")
        self.assertIn("rules/rules_index.md", text,
                      "政策条文必须指向索引，否则没人知道去哪维护")

    def test_the_index_records_the_maintenance_hook(self):
        text = INDEX.read_text(encoding="utf-8")
        self.assertIn("rules/**", text)
        self.assertIn("P1", text, "钩子必须写明违规级别，否则 QA 无从判")

    def test_worker_charter_carries_the_hook(self):
        text = (RULES / "charters" / "worker.md").read_text(encoding="utf-8")
        self.assertIn("rules_index.md", text)


if __name__ == "__main__":
    unittest.main()
