"""#197: `rules/rules_index.md` coverage, and the guard against wording assertions.

Two properties, both mechanism-level:

* **the index covers the rule tree.** Every shipped rule file is registered, and
  every path the index names still exists. A registry that drifts from the tree
  is worse than none: it answers "registered" for a file that moved and says
  nothing about the one that is new.
* **no test asserts rule *wording*.** Policy is `session_contract.md` §9
  (user 2026-12-03): tests may assert a rule's *mechanism* -- the file exists,
  it loads, the layer count is right, a pointer resolves -- and never its
  sentence. The guard below is what makes that policy enforceable instead of
  aspirational.

The guard is deliberately narrow. It fires only when a literal is compared
against text that came out of a `rules/**.md` read. A literal that merely *also*
appears in a rule file is not a defect: engine protocol tokens such as the QA
verdict marker are quoted as examples inside `qa.md`, yet the assertion under
test is about engine output, not about the rule.

Run: ``python -m pytest tests/test_rules_index.py -q``
"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "rules"
INDEX = RULES / "rules_index.md"
TESTS = ROOT / "tests"

#: The guard reads this file too, and it necessarily contains rule *examples*.
#: Excluded by path, not by name pattern, so a rename cannot silently widen it.
SELF = Path(__file__).resolve()

_ASSERT_NAMES = {"assertIn", "assertNotIn", "assertEqual", "assertNotEqual",
                 "assertTrue", "assertFalse"}
_CJK = re.compile(r"[\u3400-\u9fff]")


def _is_prose(text: str) -> bool:
    """A sentence, not an identifier or a path.

    ``rules/shared/rules/x.md`` has no space and is not prose. ``[QA] 结论：通过``
    and ``degraded -> degraded is never a recovery`` are, and that is the point:
    only prose can be a wording assertion.
    """
    if "/" in text or "\\" in text:
        return False
    if _CJK.search(text):
        return len(text) >= 6
    return len(text.split()) >= 4 and len(text) >= 16


def _names_rule_root(seg: str) -> bool:
    """Does this expression name the ``rules`` directory as a path component?

    Two spellings are in use: ``Path("rules/charters/worker.md")`` and the
    composed ``ROOT / "rules" / "charters"``. The second puts whitespace and a
    ``/`` operator between the quote and the separator, so a single
    ``"rules/`` pattern misses it -- and that is exactly the shape the old
    ``_prose()`` tests used.
    """
    if re.search(r"""["']rules[/\\]""", seg):
        return True
    return bool(re.search(r"""["']rules["']""", seg)) and "/" in seg


def _rule_rooted(name: str, assigns: dict[str, list[ast.expr]], src: str,
                 seen: set[str]) -> bool:
    """Is ``name`` bound to something whose path points into ``rules/``?"""
    if name in seen:
        return False
    seen.add(name)
    for value in assigns.get(name, []):
        seg = ast.get_source_segment(src, value) or ""
        if _names_rule_root(seg):
            return True
        if isinstance(value, ast.Name) and _rule_rooted(value.id, assigns,
                                                         src, seen):
            return True
        for sub in ast.walk(value):
            if isinstance(sub, ast.Name) and _rule_rooted(sub.id, assigns,
                                                          src, seen):
                return True
    return False


def _collect_assigns(tree: ast.AST) -> dict[str, list[ast.expr]]:
    out: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    out.setdefault(tgt.id, []).append(node.value)
    return out


def _rule_text_names(tree: ast.AST, src: str) -> set[str]:
    """Names holding text read out of a rule file, through one helper call.

    Two hops is the whole budget on purpose. A deeper chain stops looking like
    "read the charter, assert its sentence" and starts looking like a fixture
    builder, where the assertion is legitimately about the built value.
    """
    assigns = _collect_assigns(tree)
    # ``_collect_assigns`` is O(nodes); hand the same map to each lookup rather
    # than recomputing it per name, which made the tree scan quadratic.
    rooted = {n for n in assigns
              if _rule_rooted(n, assigns, src, set())}

    #: helpers that read a file and hand the text back, e.g. ``def _prose(path)``.
    #: The helper itself usually takes the path as a parameter, so it names no
    #: rule root -- the *call site* is what decides.
    readers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        body_seg = ast.get_source_segment(src, node) or ""
        if "read_text" in body_seg:
            readers.add(node.name)

    out: set[str] = set()

    def reads_rule_text(value: ast.expr) -> bool:
        seg = ast.get_source_segment(src, value) or ""
        for sub in ast.walk(value):
            if not isinstance(sub, ast.Call):
                continue
            fname = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
            # ``Path(...).read_text()`` directly on a rule path
            if fname == "read_text" and (_names_rule_root(seg)
                                         or any(n in seg for n in rooted)):
                return True
            # ``body = _prose(DIR / "worker.md")``: the argument is rooted
            if fname in readers:
                for arg in list(sub.args) + [k.value for k in sub.keywords]:
                    arg_seg = ast.get_source_segment(src, arg) or ""
                    if _names_rule_root(arg_seg) or any(
                            n in arg_seg for n in rooted | out):
                        return True
                    if isinstance(arg, ast.Name) and arg.id in rooted | out:
                        return True
        return False

    for name, values in assigns.items():
        if any(reads_rule_text(v) for v in values):
            out.add(name)
    # propagation: ``text = _prose(...)`` then ``block = text.split(...)``
    for _ in range(3):
        grew = False
        for name, values in assigns.items():
            if name in out:
                continue
            for value in values:
                if any(isinstance(sub, ast.Name) and sub.id in out
                       for sub in ast.walk(value)):
                    out.add(name)
                    grew = True
                    break
        if not grew:
            break
    return out


def _reads_rule_text_inline(expr: ast.expr, src: str,
                            rooted: set[str] | None = None,
                            tainted: set[str] | None = None) -> bool:
    """Is this expression itself a read of a rule file?

    Covers ``f.read_text()`` where ``f`` is a rooted or already-tainted name,
    and the direct ``Path("rules/...").read_text()`` spelling. Without the name
    case, the most straightforward wording assertion --
    ``assertIn(lit, f.read_text())`` with no intermediate variable -- slips
    past a check that only looks for the literal path.
    """
    rooted = rooted or set()
    tainted = tainted or set()
    seg = ast.get_source_segment(src, expr) or ""
    if "read_text" in seg and _names_rule_root(seg):
        return True
    for sub in ast.walk(expr):
        if not isinstance(sub, ast.Call):
            continue
        fname = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
        if fname != "read_text":
            continue
        receiver = getattr(sub.func, "value", None)
        if isinstance(receiver, ast.Name) and (
                receiver.id in rooted or receiver.id in tainted):
            return True
        inner = ast.get_source_segment(src, sub.func) or ""
        if _names_rule_root(inner) or _names_rule_root(seg):
            return True
    return False


def wording_assertions(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """``(lineno, literal)`` for every prose literal asserted against rule text."""
    # Cheap pre-filter: a file that never names a rule file cannot assert one's
    # wording. This keeps the tree-wide scan at ~1 s instead of ~65 s, and the
    # guard has to run on every delivery, so the cost is part of its design.
    if "rules" not in source and "charter" not in source:
        return []
    tree = ast.parse(source, filename=filename)
    tainted = _rule_text_names(tree, source)
    assigns = _collect_assigns(tree)
    root_names = {n for n in assigns
                  if _rule_rooted(n, assigns, source, set())}
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if name not in _ASSERT_NAMES:
            continue
        args = list(node.args)
        if len(args) < 2:
            continue
        # assertIn(needle, hay) / assertEqual(a, b): try both orders
        for needle, hay in ((args[0], args[1]), (args[1], args[0])):
            if not isinstance(needle, ast.Constant) or not isinstance(needle.value, str):
                continue
            holds_rule_text = (
                (isinstance(hay, ast.Name) and (hay.id in tainted
                                                or hay.id in root_names))
                or _reads_rule_text_inline(hay, source, root_names, tainted)
            )
            if not holds_rule_text:
                continue
            if not _is_prose(needle.value):
                continue
            hits.append((node.lineno, needle.value))
            break
    return hits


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
