"""The base stylesheet: one token source, five layers, one palette (#175).

Why this case set exists
------------------------
``workbench_ui_style`` and ``at_style`` each carried their own ``:root`` with 14
names in common, copied by hand — a palette decision with two places to drift.
They now import :mod:`super_agent.workbench_ui_tokens`, and these cases hold the
three properties that make that shared source worth having: one layer order, one
hue driving every colour, and a dark block that overrides every semantic name (a
name left out silently keeps its light value on a dark page).

Two of these were found the hard way in r2 and are pinned so they stay found: a
``var(--ui-ok)`` naming a token that did not exist (CSS falls back silently), and
a reset that zeroed ``p`` in a page whose layout has no grid to carry the gap.

Run: ``python -m pytest tests/test_workbench_ui_tokens.py -q``
"""
from __future__ import annotations

import re
import unittest

from super_agent import at_style, workbench_ui_style, workbench_ui_tokens

#: The layers, in the order ``reporter_style`` established and #175 adopted. Read
#: from the token module rather than typed a second time: this tuple and the one
#: in ``test_workbench_ui_base`` were the same fact written twice (#189 判据 3).
#: The declaration is ``@layer a, b, …;``; the at-rule and terminator are stripped.
LAYERS = tuple(name.strip() for name in
               workbench_ui_tokens.LAYERS.split(";", 1)[0]
               .split(None, 1)[1].split(","))


class OneTokenSource(unittest.TestCase):
    """Two stylesheets, one palette: no colour literal outside the token module."""

    #: Selectors may write a hex or an ``hsl()`` only in the token module; a rule
    #: that writes one is a colour the dark theme cannot reach.
    LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")

    def test_every_token_a_rule_references_is_defined(self):
        """``var(--ui-ok)`` with no ``--ui-ok`` is silent: it inherits, no error.

        Found while fixing r2 — the badge rule I had just written named a token
        that r1's rewrite dropped, and nothing complained. CSS does not fail on an
        undefined custom property; it falls back to the inherited value, so the
        page looks *nearly* right. This is the check that makes that loud.
        """
        defined = set(re.findall(r"(--[\w-]+)\s*:", workbench_ui_tokens.TOKENS))
        declared: set[str] = set()
        for module in (workbench_ui_style, at_style):
            declared.update(re.findall(r"var\((--[\w-]+)", module.STYLE))
        self.assertEqual(sorted(declared - defined), [],
                         "这些 var() 在 token 源里没有定义，浏览器会静默继承")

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


class ParagraphRhythm(unittest.TestCase):
    """P1-3: the reset must not leave adjacent paragraphs touching.

    QA 7347713886 measured ``/config/write`` as ten ``</p><p>`` pairs with no
    space. The measurement was markup adjacency, which no stylesheet can change —
    what a stylesheet decides is the *computed* margin, so that is what is pinned
    here. A test on the markup count would fail forever and teach nothing.
    """

    def test_a_paragraph_keeps_a_bottom_margin(self):
        sheet = workbench_ui_style.STYLE
        base = re.search(r"@layer base \{(.*?)\n\}", sheet, re.DOTALL)
        self.assertIsNotNone(base)
        rule = re.search(r"(?:^|\n)\s*p \{([^}]*)\}", base.group(1))
        self.assertIsNotNone(rule, "base 层没有给 p 定段距，reset 的 margin:0 就没人翻回来")
        self.assertRegex(rule.group(1), r"margin-block:\s*0 var\(--ui-space-\d\)",
                         "p 的下边距必须是一个非零 token，不能用 0")

    def test_the_rule_is_not_in_the_reset_layer(self):
        """Order, not preference: the same declaration in ``reset`` loses.

        ``reset`` is declared first, so a ``p`` margin there is overridden by
        nothing — but it also means the page has no stated rhythm anywhere. The
        margin belongs after the zeroing, in the layer a reader looks to for the
        page's own vertical spacing.
        """
        reset = re.search(r"@layer reset \{(.*?)\n\}", workbench_ui_style.STYLE, re.DOTALL)
        self.assertIsNotNone(reset)
        self.assertNotRegex(reset.group(1), r"(?:^|\n)\s*p \{",
                            "reset 只负责清零，段距写进 base")


class DarkMode(unittest.TestCase):
    """Every semantic colour is overridden, so a dark page has no light leak."""

    def _names(self, block: str) -> set[str]:
        return set(re.findall(r"(--[\w-]+)\s*:", block))

    def test_every_semantic_colour_is_overridden_for_dark(self):
        """Derived from ``SEMANTIC``, so a new colour cannot slip past the list.

        r2 kept a hand-written prefix list here and left ``--ui-ok`` out of it, so
        deleting the dark value of a token the list did not know stayed green
        while the worker's own script caught it (QA 7349647299 P1-B). The rule is
        now the property that made a token a colour in the first place — it
        declares an ``hsl(...)`` value — rather than a list someone must remember
        to extend.
        """
        coloured = {name for name, value
                    in re.findall(r"(--ui-[\w-]+)\s*:([^;\n]*)", workbench_ui_tokens.SEMANTIC)
                    if "hsl(" in value}
        self.assertGreaterEqual(len(coloured), 8, sorted(coloured))
        self.assertIn("--ui-ok", coloured, "白名单必须覆盖 --ui-ok")
        dark = self._names(workbench_ui_tokens.DARK)
        self.assertEqual(sorted(coloured - dark), [], "这些颜色在暗色下会沿用亮色值")

    def test_the_dark_block_is_reachable_by_the_media_query(self):
        self.assertIn("@media (prefers-color-scheme: dark)", workbench_ui_tokens.TOKENS)

    def test_color_scheme_is_declared_on_root(self):
        root = re.search(r":root\s*\{(.*?)\n  \}", workbench_ui_tokens.TOKENS, re.DOTALL)
        self.assertIsNotNone(root)
        self.assertIn("color-scheme: light dark", root.group(1))


if __name__ == "__main__":
    unittest.main()
