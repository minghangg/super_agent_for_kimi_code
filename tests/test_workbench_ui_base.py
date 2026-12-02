"""The base stylesheet: one token source, five layers, closed class vocabulary (#175).

What these cases hold, and why each one exists
----------------------------------------------
* **Every class a page names is styled.** ``chip``, ``expiry``, ``tag`` and
  ``grid`` were used by three page modules while being undefined in the
  stylesheet, so ``/config/write`` rendered its fields as bare browser controls
  and the home page's bucket counts came out with no styling at all. Nothing
  caught it because every existing assertion was about the *markup*; a class name
  is a claim that CSS answers it, and this is the case that reads the claim.
* **The declaration is one string per concerns.** ``workbench_ui_style`` and
  ``at_style`` import the same tokens, so a colour cannot be changed in one page
  and left stale in the other. The check is structural: neither file may write a
  colour literal outside the token module.
* **The layer order is declared, not implied.** A rule in ``components`` beats
  one in ``base`` because of the ``@layer`` statement, not because of where it
  sits. ``reporter_style`` already relies on this; the workbench now does too.
* **Dark mode covers every semantic name.** A colour left out of the dark block
  silently keeps its light value on a dark page — the failure
  ``test_at_serve_page`` §P8b pins for the one token a previous pass forgot.
* **One hue drives the palette.** Changing the workbench's colour is editing
  ``--hue``, not seventeen literals: the literal tier may name a hue, and the
  semantic tier may only reference one.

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


def _classes_used() -> dict[str, set[str]]:
    """``class -> files that name it``, read from every page module.

    A regular expression rather than the AST on purpose: the class attribute is
    built by f-strings in several places (``class="block {cls}"``), and the point
    is which *names* appear, not which values. ``{cls}`` is a placeholder and is
    skipped, so a page that interpolates its verdict class still has to come from
    one of the four literal names.
    """
    used: dict[str, set[str]] = {}
    for path in sorted((ROOT / "super_agent").glob("workbench_ui_*page*.py")):
        text = path.read_text(encoding="utf-8")
        for raw in re.findall(r'class="([^"]*)"', text):
            for name in raw.split():
                if name.startswith("{"):
                    continue
                used.setdefault(name, set()).add(path.name)
    return used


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


def _styled(sheet: str) -> set[str]:
    """Classes that a rule styles **on the element itself**.

    Only the *last* compound selector of each comma-separated part counts. That
    is the difference this test exists to see: ``, .grid button { ... }`` styles a
    button inside the grid, and reading that as "``grid`` is styled" is exactly
    how ``/config/write`` shipped a bare form — a name appearing somewhere is not
    the same as the name having a rule.
    """
    styled: set[str] = set()
    for selector in _selectors(sheet):
        for part in selector.split(","):
            compound = part.strip().split()[-1] if part.strip() else ""
            styled.update(re.findall(r"\.([A-Za-z][\w-]*)", compound))
    return styled


class TheClassVocabularyIsClosed(unittest.TestCase):
    """Criterion 2: a page may not name a class the base does not style."""

    def test_every_class_a_page_uses_is_defined(self):
        used = _classes_used()
        styled = _styled(workbench_ui_style.STYLE)
        missing = {name: files for name, files in used.items() if name not in styled}
        self.assertEqual(missing, {},
                         "页面用了但样式表没定义的类（/config/write 的表单就是这样变成"
                         f"裸控件的）：{missing}")

    def test_the_four_classes_that_were_missing_are_defined(self):
        """The named regressions, checked by name so the fix cannot be undone.

        ``grid`` and ``tag`` are the configuration form (#151), ``chip`` the home
        page's bucket count, ``expiry`` the age of a needs-person row.
        """
        styled = _styled(workbench_ui_style.STYLE)
        for name in ("chip", "expiry", "tag", "grid"):
            self.assertIn(name, styled, name)

    def test_the_scan_actually_sees_the_pages(self):
        """A scan that found nothing would pass the case above vacuously."""
        used = _classes_used()
        self.assertGreaterEqual(len(used), 10, sorted(used))
        self.assertIn("hint", used)
        self.assertIn("grid", used)


class OneTokenSource(unittest.TestCase):
    """Two stylesheets, one palette: no colour literal outside the token module."""

    #: Selectors may write a hex or an ``hsl()`` only in the token module; a rule
    #: that writes one is a colour the dark theme cannot reach.
    LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")

    def test_the_sheets_write_no_colour_of_their_own(self):
        """Everything after the shared tokens is rules only — no colour literal.

        The scan starts where the token block ends: the tokens legitimately hold
        ``hsl(...)``, and a rule that repeats one is a colour the dark theme
        cannot reach. Reading the *string* rather than the file also keeps the
        issue numbers in this module's own comments out of the match.
        """
        for module in (workbench_ui_style, at_style):
            rules = module.STYLE[len(workbench_ui_tokens.TOKENS):]
            # CSS comments are dropped first: ``(#151)`` in a note about why the
            # form is styled is not a colour, and matching it would push the fix
            # towards deleting the explanation.
            rules = re.sub(r"/\*.*?\*/", "", rules, flags=re.DOTALL)
            hits = self.LITERAL.findall(rules)
            self.assertEqual(hits, [], f"{module.__name__} 自己写了颜色：{hits}")

    def test_both_sheets_start_with_the_same_layer_order(self):
        for module in (workbench_ui_style, at_style):
            self.assertTrue(module.STYLE.startswith(workbench_ui_tokens.TOKENS),
                            module.__name__)

    def test_the_shared_token_string_is_prepended_once(self):
        """Not twice: a doubled ``@layer`` statement is legal CSS and wrong HTML."""
        style = workbench_ui_style.STYLE
        self.assertEqual(style.count("@layer reset, base, theme, components, "
                                     "utilities;"), 1)

    def test_every_layer_is_declared_and_used(self):
        style = workbench_ui_style.STYLE
        for layer in LAYERS:
            self.assertIn(f"@layer {layer} {{", style, layer)

    def test_one_hue_drives_every_semantic_colour(self):
        """Criterion 3: re-colouring is one number, not seventeen literals."""
        tokens = workbench_ui_tokens.TOKENS
        literals = workbench_ui_tokens.LITERALS
        semantic = workbench_ui_tokens.SEMANTIC
        self.assertIn("--hue:", literals)
        self.assertNotIn("--hue:", semantic, "语义层不该再定义色相")
        # Every semantic colour that is a hue must name the literal one.
        coloured = [line for line in semantic.splitlines() if "hsl(" in line]
        self.assertGreaterEqual(len(coloured), 8, coloured)
        for line in coloured:
            self.assertRegex(line, r"var\(--hue(-warn|-bad|-ok)?\)", line)
        self.assertIn("--hue", tokens)


class DarkMode(unittest.TestCase):
    """Every semantic colour is overridden, so a dark page has no light leak."""

    def _names(self, block: str) -> set[str]:
        return set(re.findall(r"(--[\w-]+)\s*:", block))

    def test_every_semantic_colour_is_overridden_for_dark(self):
        declared = self._names(workbench_ui_tokens.SEMANTIC)
        coloured = {name for name in declared
                    if name.startswith(("--ui-paper", "--ui-surface", "--ui-ink",
                                        "--ui-muted", "--ui-rule", "--ui-accent",
                                        "--ui-on-accent", "--ui-warn", "--ui-bad"))}
        dark = self._names(workbench_ui_tokens.DARK)
        self.assertEqual(sorted(coloured - dark), [], "这些颜色在暗色下会沿用亮色值")

    def test_the_dark_block_is_reachable_by_the_media_query(self):
        self.assertIn("@media (prefers-color-scheme: dark)", workbench_ui_tokens.TOKENS)

    def test_color_scheme_is_declared_on_root(self):
        root = re.search(r":root\s*\{(.*?)\n  \}", workbench_ui_tokens.TOKENS, re.DOTALL)
        self.assertIsNotNone(root)
        self.assertIn("color-scheme: light dark", root.group(1))


class NoPageLocalCss(unittest.TestCase):
    """Criterion 1: the styling lives in the base, not in a page."""

    def test_no_page_module_carries_an_inline_style_attribute(self):
        offenders = []
        for path in sorted((ROOT / "super_agent").glob("workbench_ui_*page*.py")):
            if 'style="' in path.read_text(encoding="utf-8"):
                offenders.append(path.name)
        self.assertEqual(offenders, [], "内联样式不能用主题覆盖，也不能被基础样式统一")

    def test_the_base_defines_the_element_defaults_pages_rely_on(self):
        """A page writes ``<table>`` and gets the base's table, not a browser's."""
        style = workbench_ui_style.STYLE
        for element in ("body", "table", "th, td", "nav a", "header.bar",
                        "dl.kv", "footer", "main"):
            self.assertIn(f"{element} {{", style, element)


if __name__ == "__main__":
    unittest.main()
