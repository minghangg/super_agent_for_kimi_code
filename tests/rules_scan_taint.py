"""Taint tracking: which names in a test hold text read from a rule file.

The guard's precision depends entirely on this file. A naive check asks "does
this literal appear in a rule?", which flags every engine protocol token quoted
as an example inside ``qa.md``. Tracking the *source* instead means only text
that demonstrably came out of a ``rules/**.md`` read counts.

One hop through a local helper is the budget (``body = _prose(path)``). A deeper
chain stops looking like "read the charter, assert its sentence" and starts
looking like a fixture builder, where asserting on the built value is correct.
"""
from __future__ import annotations

import ast

from rules_scan_tokens import collect_assigns, names_rule_root


def rule_rooted(name: str, assigns: dict[str, list[ast.expr]], src: str,
                seen: set[str]) -> bool:
    """Is ``name`` bound to something whose path points into ``rules/``?"""
    if name in seen:
        return False
    seen.add(name)
    for value in assigns.get(name, []):
        seg = ast.get_source_segment(src, value) or ""
        if names_rule_root(seg):
            return True
        if isinstance(value, ast.Name) and rule_rooted(value.id, assigns,
                                                      src, seen):
            return True
        for sub in ast.walk(value):
            if isinstance(sub, ast.Name) and rule_rooted(sub.id, assigns,
                                                         src, seen):
                return True
    return False


def rule_root_names(tree: ast.AST, src: str) -> set[str]:
    """Names bound to a ``rules/`` path (a file, a directory, a joined path)."""
    assigns = collect_assigns(tree)
    return {n for n in assigns if rule_rooted(n, assigns, src, set())}


def rule_text_names(tree: ast.AST, src: str) -> set[str]:
    """Names holding text read out of a rule file, through one helper call."""
    assigns = collect_assigns(tree)
    # ``collect_assigns`` is O(nodes); hand the same map to each lookup rather
    # than recomputing it per name, which made the tree scan quadratic.
    rooted = rule_root_names(tree, src)

    #: helpers that read a file and hand the text back, e.g. ``def _prose(path)``.
    #: The helper itself usually takes the path as a parameter, so it names no
    #: rule root -- the *call site* is what decides.
    readers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        body_seg = ast.get_source_segment(src, node) or ""
        if "read_text" in body_seg or "read()" in body_seg:
            readers.add(node.name)

    #: ``with open("rules/…") as f:`` -- ``f`` is a rule-file handle, and
    #: ``t = f.read()`` gives rule text. Track the alias, not just the binds.
    file_handles: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            if getattr(call.func, "id", None) != "open":
                continue
            rooted_open = any(
                names_rule_root(ast.get_source_segment(src, a) or "")
                or (isinstance(a, ast.Name) and a.id in rooted)
                for a in call.args)
            target = item.optional_vars
            if rooted_open and isinstance(target, ast.Name):
                file_handles.add(target.id)

    out: set[str] = set()

    def reads_rule_text(value: ast.expr) -> bool:
        seg = ast.get_source_segment(src, value) or ""
        for sub in ast.walk(value):
            if not isinstance(sub, ast.Call):
                continue
            fname = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
            # ``Path(...).read_text()`` directly on a rule path
            if fname == "read_text" and (names_rule_root(seg)
                                         or any(n in seg for n in rooted)):
                return True
            # ``t = f.read()`` where ``f`` came from ``with open("rules/…")``
            receiver = getattr(sub.func, "value", None)
            if fname == "read" and isinstance(receiver, ast.Name) \
                    and receiver.id in file_handles:
                return True
            # ``body = _prose(DIR / "worker.md")``: the argument is rooted
            if fname in readers:
                for arg in list(sub.args) + [k.value for k in sub.keywords]:
                    arg_seg = ast.get_source_segment(src, arg) or ""
                    if names_rule_root(arg_seg) or any(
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
