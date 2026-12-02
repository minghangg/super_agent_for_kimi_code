"""The class vocabulary: every class a page names must be styled (#175).

Why this case set exists
------------------------
``chip``, ``expiry``, ``tag`` and ``grid`` were used by page modules while being
undefined in the stylesheet, so ``/config/write`` rendered its fields as bare
browser controls. Nothing caught it because every existing assertion was about
the *markup*; a class name is a claim that CSS answers it, and this is the case
that reads the claim.

Three ways the check can be wrong, each pinned below:

* **scanning by filename** — r1 globbed ``*page*.py``, so moving the primitives
  into ``workbench_ui_shell`` took them out of the scan (QA 7347713886 P1-2);
* **matching a name anywhere in a selector** — ``, .grid button`` is not a rule
  for ``.grid``, and a name-only check called a bare form styled;
* **ignoring the element** — ``section.notices`` does not style
  ``<p class="notices">``, nor ``section.block.state--ok`` a ``<span>``.

Run: ``python -m pytest tests/test_workbench_ui_base.py -q``
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from super_agent import at_style, workbench_ui_style, workbench_ui_tokens

ROOT = Path(__file__).resolve().parent.parent
STYLE_MODULE = ROOT / "super_agent" / "workbench_ui_style.py"

#: The layers, in the order ``reporter_style`` established and #175 adopted.
LAYERS = ("reset", "base", "theme", "components", "utilities")


#: A ``class=`` attribute in either quote style. Single quotes were silently
#: skipped in r1, which is the same hole in a narrower form (QA P1-2 附带).
CLASS_ATTR = re.compile(r"""class=(?:"([^"]*)"|'([^']*)')""")


def _markup_modules() -> list[Path]:
    """Every module that can emit a ``class=`` attribute.

    Not ``*page*.py``: since #175 the shell and the two shared fragments
    (``workbench_ui_shell``, ``workbench_ui_states``, ``workbench_ui_envelope``)
    emit markup without being named "page", and r1's glob left them unscanned —
    an injected ``class="eyebrow zzneverstyled"`` in the shell stayed green
    (QA 7347713886 P1-2). The scan is by content, not by filename, so the next
    module that grows markup is covered the moment it exists.
    """
    return [path for path in sorted((ROOT / "super_agent").glob("workbench_ui_*.py"))
            if CLASS_ATTR.search(path.read_text(encoding="utf-8"))]


def _class_tokens(raw: str) -> tuple[list[str], list[str]]:
    """Split one ``class`` attribute into ``(literal names, placeholder prefixes)``.

    ``class="block {cls}"`` and ``class="expiry expiry--{state}"`` are both real
    markup, and treating the second word as a literal name would ask the
    stylesheet to define the string ``expiry--{state}`` (r2 red). What can be
    checked without running the page is the **prefix**: if a token interpolates,
    at least one styled class must start with the part before the brace, or the
    page is naming a family the base never styles.
    """
    names, prefixes = [], []
    for token in raw.split():
        if "{" not in token:
            names.append(token)
            continue
        prefix = token.split("{", 1)[0]
        if prefix:
            prefixes.append(prefix)
    return names, prefixes


def _classes_used() -> dict[str, set[str]]:
    """``class -> files that name it``, read from every markup module.

    A regular expression rather than the AST on purpose: the class attribute is
    built by f-strings in several places (``class="block {cls}"``), and the point
    is which *names* appear, not which values.
    """
    used: dict[str, set[str]] = {}
    for path in _markup_modules():
        text = path.read_text(encoding="utf-8")
        for double, single in CLASS_ATTR.findall(text):
            names, _prefixes = _class_tokens(double or single)
            for name in names:
                used.setdefault(name, set()).add(path.name)
    return used


def _class_prefixes() -> dict[str, set[str]]:
    """``placeholder prefix -> files``, the half a static scan can still check."""
    out: dict[str, set[str]] = {}
    for path in _markup_modules():
        text = path.read_text(encoding="utf-8")
        for double, single in CLASS_ATTR.findall(text):
            _names, prefixes = _class_tokens(double or single)
            for prefix in prefixes:
                out.setdefault(prefix, set()).add(path.name)
    return out


def _selectors(sheet: str) -> list[str]:
    """Every rule's selector text, in document order, at-rules excluded.

    A brace-counting scan rather than one regex: a selector may sit inside
    ``@media``/``@layer`` and a regex that ignores nesting reports the wrapper as
    a selector, which is how a name in an at-rule prelude would look styled.
    """
    sheet = re.sub(r"/\*.*?\*/", "", sheet, flags=re.DOTALL)
    out, buf, depth = [], [], 0
    for char in sheet:
        if char == "{":
            head = "".join(buf).strip()
            buf = []
            depth += 1
            if head.startswith("@"):
                continue
            out.append(head)
        elif char == "}":
            buf = []
            depth = max(0, depth - 1)
        else:
            buf.append(char)
    return out


def _used_elements() -> dict[str, dict[str, set[str]]]:
    """``class -> tag -> co-classes``, read from every markup module.

    ``_classes_used`` answers "is this name mentioned"; this answers "*where*",
    which is what a selector has to match. The difference is the whole of QA
    7347713886's second half: ``notices`` was "defined" only as
    ``section.notices`` while five modules print ``<p class="notices">``, and
    ``state--ok`` only as ``section.block.state--ok`` while the audit page prints
    ``<span class="state--ok">``. Both read as covered to a name-only check.
    """
    used: dict[str, dict[str, set[str]]] = {}
    for path in _markup_modules():
        text = path.read_text(encoding="utf-8")
        for tag, double, single in ELEMENT_ATTR.findall(text):
            names, _prefixes = _class_tokens(double or single)
            for name in names:
                peers = used.setdefault(name, {}).setdefault(tag, set())
                peers.update(other for other in names if other != name)
    return used


#: A start tag that carries a ``class=`` attribute, in either quote style.
ELEMENT_ATTR = re.compile(
    r"""<([a-zA-Z][\w-]*)\b[^>]*?\bclass=(?:"([^"]*)"|'([^']*)')""")


def _compounds(sheet: str) -> list[tuple[str | None, frozenset[str]]]:
    """``(type selector or None, classes)`` for the last compound of each part.

    Only the last compound: ``, .grid button { ... }`` styles a button *inside*
    the grid, and reading that as "``grid`` is styled" is how ``/config/write``
    shipped a bare form.
    """
    out: list[tuple[str | None, frozenset[str]]] = []
    for selector in _selectors(sheet):
        for part in selector.split(","):
            tokens = part.strip().split()
            if not tokens:
                continue
            compound = tokens[-1]
            tag = re.match(r"([a-zA-Z][\w-]*)", compound)
            out.append((tag.group(1).lower() if tag else None,
                        frozenset(re.findall(r"\.([A-Za-z][\w-]*)", compound))))
    return out


class TheClassVocabularyIsClosed(unittest.TestCase):
    """Criterion 2: a page may not name a class the base does not style."""

    def test_every_class_a_page_uses_is_defined(self):
        used = _classes_used()
        styled = {name for _tag, classes in _compounds(workbench_ui_style.STYLE)
                  for name in classes}
        missing = {name: files for name, files in used.items() if name not in styled}
        self.assertEqual(missing, {},
                         "页面用了但样式表没定义的类（/config/write 的表单就是这样变成"
                         f"裸控件的）：{missing}")

    def test_an_interpolated_class_names_a_family_the_base_styles(self):
        """``expiry--{state}`` cannot be resolved statically, its prefix can.

        The alternative — skipping the token — is what let the three
        ``expiry--*`` rules sit unused until r2: nobody noticed the markup never
        named them. Requiring a styled class to start with the prefix keeps the
        interpolated form honest without pretending to evaluate the f-string.
        """
        styled = {name for _tag, classes in _compounds(workbench_ui_style.STYLE)
                  for name in classes}
        missing = {prefix: files for prefix, files in _class_prefixes().items()
                   if not any(name.startswith(prefix) for name in styled)}
        self.assertEqual(missing, {},
                         f"这些插值类的前缀在样式表里没有对应类：{missing}")

    def test_every_class_is_defined_on_the_element_that_uses_it(self):
        """A name with a rule for another tag is not a styled element.

        The second half of QA 7347713886 P1-2: ``notices`` was defined only as
        ``section.notices`` while five modules print ``<p class="notices">``, and
        ``span.state--ok`` had no rule at all — the audits page's 成功/失败 badge
        was unstyled. A name-only check calls both covered.
        """
        compounds = _compounds(workbench_ui_style.STYLE)
        problems = []
        for name, by_tag in _used_elements().items():
            for tag, peers in by_tag.items():
                if not any(classes and name in classes
                           and (rule_tag is None or rule_tag == tag)
                           and peers <= classes | {name}
                           for rule_tag, classes in compounds):
                    problems.append(f"<{tag} class=\"{name}\">（同元素还有 "
                                    f"{sorted(peers) or '无'}）没有匹配的规则")
        self.assertEqual(problems, [],
                         "这些标记没有对应的元素级规则：\n" + "\n".join(sorted(problems)))

    def test_the_four_classes_that_were_missing_are_defined(self):
        """The named regressions, checked by name so the fix cannot be undone.

        ``grid`` and ``tag`` are the configuration form (#151), ``chip`` the home
        page's bucket count, ``expiry`` the age of a needs-person row.
        """
        styled = {name for _tag, classes in _compounds(workbench_ui_style.STYLE)
                  for name in classes}
        for name in ("chip", "expiry", "tag", "grid"):
            self.assertIn(name, styled, name)

    def test_the_scan_actually_sees_the_pages(self):
        """A scan that found nothing would pass the case above vacuously."""
        used = _classes_used()
        self.assertGreaterEqual(len(used), 10, sorted(used))
        self.assertIn("hint", used)
        self.assertIn("grid", used)




if __name__ == "__main__":
    unittest.main()
