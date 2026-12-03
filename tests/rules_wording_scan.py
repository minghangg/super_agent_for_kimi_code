"""AST scanner: does a test assert the *wording* of a rule file?

Policy is `rules/charters/session_contract.md` §9 (user 2026-12-03): tests may
assert a rule's **mechanism** -- the file exists, it loads, the layer count is
right, a pointer resolves -- and never its sentence. This module is what makes
that policy enforceable instead of aspirational; `tests/test_rules_index.py`
holds the coverage checks and the counter-examples that prove the guard fires.

**Deliberately narrow.** It fires only when a literal is compared against text
that came out of a `rules/**.md` read. A literal that merely *also* appears in a
rule file is not a defect: engine protocol tokens such as the QA verdict marker
are quoted as examples inside `qa.md`, yet the assertion under test is about
engine output, not about the rule.

Five spellings are recognised, each found by a real QA round that missed it:

1. ``self.assertIn(lit, rule_text)`` -- the method form;
2. bare ``assert lit in rule_text`` -- the repo's dominant style;
3. a read inlined into the assertion, ``lit in Path("rules/...").read_text()``;
4. ``with open("rules/...") as f: t = f.read()`` -- the handle carries the taint;
5. ``assertTrue(re.search(lit, text))`` and ``for bad in ("…",): assertNotIn(
   bad, text)`` -- the needle is indirect.
"""
from __future__ import annotations

import ast

from rules_scan_taint import rule_root_names, rule_text_names
from rules_scan_tokens import ASSERT_NAMES, is_prose, names_rule_root


def reads_rule_text_inline(expr: ast.expr, src: str,
                           rooted: set[str] | None = None,
                           tainted: set[str] | None = None) -> bool:
    """Is this expression itself a read of a rule file?

    Three spellings, all seen in real tests: ``f.read_text()``, ``open(p).read()``
    and the ``with open(p) as f: f.read()`` form. The receiver may be a rooted
    name, an already-tainted name, or a literal path. Without the name case the
    most straightforward wording assertion -- ``assertIn(lit, f.read_text())``
    with no intermediate variable -- slips past a check that only looks for the
    literal path (QA #197 P1-B).
    """
    rooted = rooted or set()
    tainted = tainted or set()

    def _n(params: set[str], node: ast.expr | None) -> bool:
        return isinstance(node, ast.Name) and node.id in params

    for sub in ast.walk(expr):
        if not isinstance(sub, ast.Call):
            continue
        fname = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
        if fname == "open":
            # ``open("rules/…")``: the rule root is the argument, not the
            # receiver, so the receiver check below would miss it.
            for arg in sub.args:
                arg_seg = ast.get_source_segment(src, arg) or ""
                if names_rule_root(arg_seg):
                    return True
                if isinstance(arg, ast.Name) and (
                        arg.id in rooted or arg.id in tainted):
                    return True
            continue
        if fname not in ("read_text", "read"):
            continue
        seg = ast.get_source_segment(src, sub.func) or ""
        if names_rule_root(seg):
            return True
        receiver = getattr(sub.func, "value", None)
        if _n(rooted, receiver) or _n(tainted, receiver):
            return True
    return False


def is_needle_in(hay: ast.expr, needle: ast.expr, src: str,
                 rooted: set[str], tainted: set[str]) -> bool:
    """Does ``hay`` hold rule text -- by name, or by an inline read?

    ``hay`` is a name for the variable forms and an expression for the inline
    ones; both are accepted here so the caller does not branch.
    """
    if isinstance(hay, ast.Name):
        return hay.id in tainted or hay.id in rooted
    if reads_rule_text_inline(hay, src, rooted, tainted):
        return True
    # ``re.search(lit, text)``: the real haystack is the second argument.
    for sub in ast.walk(hay):
        if isinstance(sub, ast.Call) and len(sub.args) >= 2:
            fn = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
            if fn in ("search", "match", "findall"):
                second = sub.args[1]
                if isinstance(second, ast.Name):
                    return second.id in tainted or second.id in rooted
                if reads_rule_text_inline(second, src, rooted, tainted):
                    return True
    return False


def prose_expr(node: ast.expr) -> str | None:
    """The prose literal inside an assertion argument, if there is one.

    Handles the literal itself and ``re.search(lit, …)`` where the needle sits
    one call down.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if is_prose(node.value) else None
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            for arg in sub.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and is_prose(arg.value):
                    return arg.value
    return None


def contains_rule_text(node: ast.expr, src: str, rooted: set[str],
                       tainted: set[str], loop_vars: dict[str, str]) -> str | None:
    """If this expression says "prose is in rule text", return the prose.

    Two shapes: the comparison ``lit in text`` (bare ``assert`` and
    ``assertIn``/``assertNotIn``), and ``re.search(lit, text)`` under
    ``assertTrue`` where there is no comparison at all.
    """
    if isinstance(node, ast.Compare):
        ops = {type(op) for op in node.ops}
        if not ops & {ast.In, ast.NotIn}:
            return None
        left, rights = node.left, node.comparators
        if not rights:
            return None
        hay = rights[0]
        if is_needle_in(hay, left, src, rooted, tainted):
            if isinstance(left, ast.Name) and left.id in loop_vars:
                return loop_vars[left.id]
            prose = prose_expr(left)
            if prose:
                return prose
            if isinstance(left, ast.Call):
                for arg in left.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                            and is_prose(arg.value):
                        return arg.value
        return None
    # ``self.assertTrue(re.search("…", text))`` -- the call is the assertion.
    if isinstance(node, ast.Call):
        fn = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if fn in ("search", "match", "findall") and len(node.args) >= 2:
            needle, hay = node.args[0], node.args[1]
            if isinstance(needle, ast.Constant) and isinstance(needle.value, str) \
                    and is_prose(needle.value) \
                    and is_needle_in(hay, needle, src, rooted, tainted):
                return needle.value
    return None


def _loop_vars(tree: ast.AST) -> dict[str, str]:
    """``for bad in ("…",): …`` -- map the loop variable back to the literal."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        literals = [e.value for e in getattr(node.iter, "elts", [])
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                    and is_prose(e.value)]
        targets = [t for t in ast.walk(node.target) if isinstance(t, ast.Name)]
        if len(literals) == 1 and len(targets) == 1:
            out[targets[0].id] = literals[0]
    return out


def wording_assertions(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """``(lineno, literal)`` for every prose literal asserted against rule text."""
    # Cheap pre-filter: a file that never names a rule file cannot assert one's
    # wording. This keeps the tree-wide scan at ~11 s instead of ~65 s, and the
    # guard has to run on every delivery, so the cost is part of its design.
    if "rules" not in source and "charter" not in source:
        return []
    tree = ast.parse(source, filename=filename)
    tainted = rule_text_names(tree, source)
    rooted = rule_root_names(tree, source)
    loop_vars = _loop_vars(tree)
    hits: list[tuple[int, str]] = []

    def _record(lineno: int, prose: str | None) -> None:
        if prose:
            hits.append((lineno, prose))

    for node in ast.walk(tree):
        # Form 1: ``self.assertIn(lit, rule_text)`` and friends. Both argument
        # orders are tried because ``assertEqual`` is symmetric.
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name in ASSERT_NAMES:
                # ``assertTrue(x)`` has one argument, so this must not require
                # two: gating on ``len(args) >= 2`` skipped the unwrap below
                # (QA #197 P1-B, the ``re.search`` form).
                if len(node.args) >= 2:
                    a, b = node.args[0], node.args[1]
                    for needle, hay in ((a, b), (b, a)):
                        if isinstance(needle, ast.Constant) and isinstance(
                                needle.value, str) and is_prose(needle.value) \
                                and is_needle_in(hay, needle, source, rooted,
                                                 tainted):
                            _record(node.lineno, needle.value)
                            break
                    # ``for bad in ("…",): assertNotIn(bad, text)`` -- the needle
                    # is a loop variable, so this form consults the loop table
                    # directly; ``assertNotIn`` is not a Compare node.
                    needle = node.args[0]
                    if isinstance(needle, ast.Name) and needle.id in loop_vars \
                            and is_needle_in(node.args[1], needle, source,
                                             rooted, tainted):
                        _record(node.lineno, loop_vars[needle.id])
                # ``assertTrue(re.search(lit, text))``: the compare lives one
                # call down, so unwrap it.
                for arg in node.args:
                    _record(node.lineno,
                            contains_rule_text(arg, source, rooted, tainted,
                                               loop_vars))
        # Form 2: a bare ``assert lit in text`` -- the repo's dominant style,
        # and the one a name-based check cannot see at all (QA #197 P1-B).
        elif isinstance(node, ast.Assert):
            _record(node.lineno,
                    contains_rule_text(node.test, source, rooted, tainted,
                                       loop_vars))
    return hits
