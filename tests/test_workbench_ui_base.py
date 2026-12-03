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

import support_ui_scan
from support_ui_scan import (
    class_prefixes,
    classes_used,
    compounds,
    is_styled_anywhere,
    markup_modules,
    modifier_bindings,
    used_elements,
)

from super_agent import workbench_ui_style, workbench_ui_tokens

#: The layers, in the order ``reporter_style`` established and #175 adopted. Read
#: from the token module rather than typed twice: both stylesheet case files used
#: to carry their own copy of this tuple, which is one palette decision written in
#: three places (#189 判据 3). The declaration is ``@layer a, b, …;`` — the names
#: are what is compared, so the at-rule and its terminator are stripped here.
LAYERS = tuple(name.strip() for name in
               workbench_ui_tokens.LAYERS.split(";", 1)[0]
               .split(None, 1)[1].split(","))


class TheClassVocabularyIsClosed(unittest.TestCase):
    """Criterion 2: a page may not name a class the base does not style."""

    def test_every_class_a_page_uses_is_defined(self):
        used = classes_used()
        styled = {name for _tag, classes in compounds(workbench_ui_style.STYLE)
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
        styled = {name for _tag, classes in compounds(workbench_ui_style.STYLE)
                  for name in classes}
        missing = {prefix: files for prefix, files in class_prefixes().items()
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
        rules = compounds(workbench_ui_style.STYLE)
        problems = []
        for name, by_tag in used_elements().items():
            for tag, peers in by_tag.items():
                if not any(classes and name in classes
                           and (rule_tag is None or rule_tag == tag)
                           and peers <= classes | {name}
                           for rule_tag, classes in rules):
                    problems.append(f"<{tag} class=\"{name}\">（同元素还有 "
                                    f"{sorted(peers) or '无'}）没有匹配的规则")
        self.assertEqual(problems, [],
                         "这些标记没有对应的元素级规则：\n" + "\n".join(sorted(problems)))

    def test_the_four_classes_that_were_missing_are_defined(self):
        """The named regressions, checked by name so the fix cannot be undone.

        ``grid`` and ``tag`` are the configuration form (#151), ``chip`` the home
        page's bucket count, ``expiry`` the age of a needs-person row.
        """
        styled = {name for _tag, classes in compounds(workbench_ui_style.STYLE)
                  for name in classes}
        for name in ("chip", "expiry", "tag", "grid"):
            self.assertIn(name, styled, name)

    def test_a_class_built_from_a_string_constant_has_a_rule(self):
        """``cls = "state--warn"`` puts a class on a page with no ``class=`` literal.

        QA 7349647299 P1-A: the configuration page's per-field marker writes
        ``class="state {cls}"`` and ``cls`` comes from a conditional between
        ``state--ok`` and ``state--warn``. The literal scan sees ``state`` and
        stops, so ``span.state--warn`` had no rule and the badge rendered as plain
        text while every assertion stayed green.

        The element is genuinely unknown here, so the judgement is the weaker
        "does the sheet answer this name at all" — using the element-matching
        rule would demand a guess about where a variable lands.
        """
        rules = compounds(workbench_ui_style.STYLE)
        problems = []
        for name, by_tag in modifier_bindings().items():
            for tag, files in by_tag.items():
                if tag is None:
                    # The tag could not be inferred; the honest question is only
                    # "is this name answered at all" (SR 7349961843 §1).
                    if not is_styled_anywhere(workbench_ui_style.STYLE, name):
                        problems.append(f"{name}（元素未知，{sorted(files)}）无任何规则")
                    continue
                if not any(classes and name in classes
                           and (rule_tag is None or rule_tag == tag)
                           for rule_tag, classes in rules):
                    problems.append(f"<{tag} class=\"{name}\">"
                                    f"（{sorted(files)}）没有匹配的规则")
        self.assertEqual(problems, [],
                         "这些由字符串常量拼出的类没有对应规则：\n"
                         + "\n".join(problems))

    def test_the_scan_actually_sees_the_pages(self):
        """A scan that found nothing would pass the case above vacuously."""
        used = classes_used()
        self.assertGreaterEqual(len(used), 10, sorted(used))
        self.assertIn("hint", used)
        self.assertIn("grid", used)




class NoPageLocalCss(unittest.TestCase):
    """Criterion 1: the styling lives in the base, not in a page."""

    def test_no_markup_module_carries_an_inline_style_attribute(self):
        offenders = [path.name for path in markup_modules()
                     if 'style="' in path.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [], "内联样式不能用主题覆盖，也不能被基础样式统一")

    def test_the_class_scan_covers_every_markup_module(self):
        """The guard that r1 lacked: 「扫不到」 must itself be a failure.

        P1-2 was not "a class was missing" but "the suite could not see the file
        it was missing from". This case pins the set, so moving markup into a new
        module cannot quietly take it out of the scan again.
        """
        emitting = {path.name for path in sorted(
            (support_ui_scan.ROOT / "super_agent").glob("workbench_ui_*.py"))
            if re.search(r"<[a-zA-Z][\w-]*\s+class=", path.read_text(encoding="utf-8"))}
        scanned = {path.name for path in markup_modules()}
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
