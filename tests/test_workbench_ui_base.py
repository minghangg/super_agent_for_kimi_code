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

    def test_no_markup_module_carries_an_inline_style_attribute(self):
        offenders = [path.name for path in _markup_modules()
                     if 'style="' in path.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [], "内联样式不能用主题覆盖，也不能被基础样式统一")

    def test_the_class_scan_covers_every_markup_module(self):
        """The guard that r1 lacked: 「扫不到」 must itself be a failure.

        P1-2 was not "a class was missing" but "the suite could not see the file
        it was missing from". This case pins the set, so moving markup into a new
        module cannot quietly take it out of the scan again.
        """
        emitting = {path.name for path in sorted(
            (ROOT / "super_agent").glob("workbench_ui_*.py"))
            if re.search(r"<[a-zA-Z][\w-]*\s+class=", path.read_text(encoding="utf-8"))}
        scanned = {path.name for path in _markup_modules()}
        self.assertEqual(emitting - scanned, set(),
                         "这些模块发 class= 却没被类覆盖测试扫到")
        for name in ("workbench_ui_shell.py", "workbench_ui_states.py",
                     "workbench_ui_envelope.py"):
            self.assertIn(name, scanned, f"{name} 必须被扫")

    def test_the_base_defines_the_element_defaults_pages_rely_on(self):
        """A page writes ``<table>`` and gets the base's table, not a browser's."""
        style = workbench_ui_style.STYLE
        for element in ("body", "table", "th, td", "nav a", "header.bar",
                        "dl.kv", "footer", "main"):
            self.assertIn(f"{element} {{", style, element)


if __name__ == "__main__":
    unittest.main()
