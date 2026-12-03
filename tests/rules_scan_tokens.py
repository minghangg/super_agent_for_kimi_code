"""Token helpers for the wording guard: what counts as prose, what is a path.

Split from ``rules_wording_scan.py`` to keep each module under the 300-logic-line
target from ``worker.md`` §3.1. These three are pure: they read their arguments
and nothing else, which is exactly why they belong here rather than beside the
AST walkers.
"""
from __future__ import annotations

import ast
import re

#: Assertion methods worth unwrapping. A bare ``assert`` is handled separately.
ASSERT_NAMES = {"assertIn", "assertNotIn", "assertEqual", "assertNotEqual",
                "assertTrue", "assertFalse"}

_CJK = re.compile(r"[\u3400-\u9fff]")


def is_prose(text: str) -> bool:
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


def names_rule_root(seg: str) -> bool:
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


def collect_assigns(tree: ast.AST) -> dict[str, list[ast.expr]]:
    """``{name: [value, …]}`` for every module/function-level assignment."""
    out: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    out.setdefault(tgt.id, []).append(node.value)
    return out
