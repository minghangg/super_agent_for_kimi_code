"""The whole site, walked as a matrix: every page × every state (#189).

Why this file exists
--------------------
#175 stopped writing assertions while the UI was still moving, on purpose: an
assertion written against a layout that is about to change is rework twice. This
is the file that pays that debt — W1–W8 have landed, so the pages are read once,
as a set, and the properties that hold for *all* of them are asked of all of them.

The matrix is the point, not a convenience. A case per page would be thirteen
cases that each remember to check thirteen things; a row per page against one set
of properties cannot forget. The four properties below were chosen because each
one fails **silently** in a browser:

* a page that raises for one state is invisible until someone opens it;
* an empty table and a section with nothing to say look the same;
* a ``var(--ui-…)`` with no definition inherits instead of erroring;
* a link to a page that no longer exists is a 404 only on click.

Two states, not one. ``empty`` is the tree a fresh deployment has; ``populated``
is the same tree with the smallest set of files that makes each section produce
rows. The failures this file is looking for are the ones that only appear when
there is nothing to show — a section that renders a bare table, an unknown mark
that turns into a blank cell, a table that loses its caption in the no-data
branch — so half the matrix is the empty half on purpose.

What is **not** here: screenshots, and any judgement about whether a page looks
right. The walkthrough's visual half is recorded in the Issue (#189 判据 1); this
file is the part that can be re-run by anyone.

Run: ``python -m pytest tests/test_workbench_ui_walkthrough.py -q``
"""
from __future__ import annotations

import re
import unittest

from iss189_support import QUESTION, build, detail_pages, use
from page_support import assert_page_invariants

from super_agent import (
    workbench_ui_paths,
    workbench_ui_serve,
    workbench_ui_style,
    workbench_ui_tokens,
    workbench_ui_view,
)
from super_agent import workbench_ui_registry as registry

#: The two states the matrix walks. Named rather than booleans so a failure says
#: which half of the walkthrough it came from.
STATES = {"empty": False, "populated": True}

#: ``var(--ui-x)`` as a page's own markup writes it — one scan for the property
#: page, one for the stylesheet the page carries.
VAR_REF = re.compile(r"var\((--[\w-]+)")
HREF = re.compile(r'href="([^"]+)"')

#: Routes a page may link to that the registry does not name as exact paths. Both
#: are pattern routes the handler resolves by shape (``workbench_ui_paths``), and
#: both are pinned below by their placeholder form rather than by a literal name.
PATTERN_ROUTES = frozenset(workbench_ui_paths.PATTERNS.values())

#: Names of the two pages the registry answers through a pattern route.
#: A constant so 渲染 and 期望集合 cannot drift apart.
DETAIL_PAGES = ("project-detail", "question-detail")


def pages() -> dict[str, str]:
    """``name -> path`` for every registry row that is a page, in table order."""
    return {row.name: row.path for row in registry.ENTRIES if row.path}


def walkthrough() -> dict[str, dict[str, str]]:
    """``state -> name -> rendered page`` for the whole matrix, rendered once.

    Rendered once and shared by the cases below: each rendering inspects a fresh
    scratch workbench, and sixteen pages × two states × one case per property
    would build six trees to read the same strings six times.
    """
    rendered: dict[str, dict[str, str]] = {}
    for state, populated in STATES.items():
        root, tmp = build(populated=populated)
        restore = use(root)
        try:
            insp = workbench_ui_view.inspect(root)
            assert insp.get("ok"), f"{state} 工作台 inspect 失败：{insp.get('errors')}"
            found = {name: registry.render_page(name, insp) for name in pages()}
            found.update(detail_pages(insp))
            rendered[state] = found
        finally:
            restore()
            tmp.cleanup()
    return rendered


class TheMatrixRenders(unittest.TestCase):
    """判据 2 first half: every page answers, in both states, as one document."""

    @classmethod
    def setUpClass(cls):
        cls.pages = walkthrough()

    def test_every_page_renders_in_every_state(self):
        """A page that needs data to render is a page that fails on a new machine."""
        expected = set(pages()) | set(DETAIL_PAGES)
        for state, rendered in self.pages.items():
            self.assertEqual(set(rendered), expected, state)

    def test_every_page_holds_the_markup_invariants_in_every_state(self):
        """One ``h1``, a caption per table, no script, no external asset.

        ``check_http`` is on: a workbench page is reached over loopback and must
        render with the network down (``workbench_ui_page``'s own rule), so a
        plain ``http://`` anywhere but the loopback URL is a page that needs a
        network the deployment does not promise.
        """
        for state, rendered in self.pages.items():
            with self.subTest(state=state):
                assert_page_invariants(self, rendered, require_meta=True,
                                       check_http=True)

    def test_no_page_is_byte_identical_between_the_two_states_by_accident(self):
        """The populated state must actually populate something.

        A fixture that failed to write its files would make every case above pass
        against the empty tree twice — the walkthrough would report "both states
        fine" while never having read a page with a row in it. Pages that are
        genuinely state-independent are listed, not silently tolerated.
        """
        #: Pages whose content does not depend on the scratch tree at all: the
        #: backup listing is empty in both states (a package is a directory with a
        #: manifest, which this walkthrough does not fabricate) and the search page
        #: has no query in either.
        #:
        #: The two detail pages are deliberately **not** here: they render a
        #: refusal box when ``index.json`` is absent and a real table when it is
        #: present, so their two states differ — that difference is the evidence
        #: this case exists to check.
        independent = {"backups", "search", "config-credentials", "migration"}
        same = {name for name in set(pages()) | set(DETAIL_PAGES)
                if self.pages["empty"][name] == self.pages["populated"][name]}
        self.assertEqual(same, independent,
                         "这些页面在两种状态下完全相同，说明填数据的夹具没生效")


class EveryLinkLands(unittest.TestCase):
    """判据 2 first half: no link on any page is a 404 waiting to be clicked."""

    @classmethod
    def setUpClass(cls):
        cls.pages = walkthrough()

    def test_every_internal_link_names_a_route_the_handler_answers(self):
        """The handler's own tables are the expectation, not a second list.

        Checked against ``serve.ROUTES`` (the same tuple the 404 body publishes) so
        a page linking to a route that was renamed is caught here rather than by a
        reader. Anchors (``#content``) are the page's own fragments and skip links,
        which ``serve`` never sees.
        """
        routes = set(workbench_ui_serve.ROUTES)
        broken = []
        for state, rendered in self.pages.items():
            for name, page in rendered.items():
                for href in sorted(set(HREF.findall(page))):
                    if href.startswith(("#", "mailto:")):
                        continue
                    target = href.split("?", 1)[0]
                    if target in routes:
                        continue
                    if self._names_a_pattern_route(target):
                        continue
                    broken.append(f"[{state}] {name}: href={href}")
        self.assertEqual(broken, [],
                         "这些链接在路由表里没有对应项：\n" + "\n".join(broken))

    def test_every_pattern_route_the_pages_use_is_still_published(self):
        """A page linking ``/projects/x`` needs ``/projects/<项目短名>`` to exist.

        Split from the case above because the failure is different: a pattern
        route is not an exact key, so dropping the placeholder while the page keeps
        linking the concrete form would pass a literal membership check and 404.
        """
        for placeholder in PATTERN_ROUTES:
            self.assertIn(placeholder, workbench_ui_serve.ROUTES, placeholder)

    def _names_a_pattern_route(self, target: str) -> bool:
        """Whether ``target`` is an instance of one of the two pattern routes."""
        return (workbench_ui_paths.project_name(target) is not None
                or workbench_ui_paths.question_id(target) is not None)


class TheStylesheetTravelsWithThePage(unittest.TestCase):
    """判据 2 second half: what a page asks for, and what it carries, agree."""

    @classmethod
    def setUpClass(cls):
        cls.pages = walkthrough()

    def test_every_token_a_page_references_is_defined(self):
        """``var(--ui-x)`` with no definition is silent — CSS inherits instead.

        The token file's own case (``test_workbench_ui_tokens``) checks the two
        *stylesheet* modules. This checks the **rendered** page: a page that emits
        a token inline, or a section that ships its own block, is outside that
        scan and would otherwise reach a browser with a missing value.
        """
        defined = set(re.findall(r"(--[\w-]+)\s*:", workbench_ui_tokens.TOKENS))
        undefined = {}
        for state, rendered in self.pages.items():
            for name, page in rendered.items():
                referenced = set(VAR_REF.findall(page))
                missing = sorted(referenced - defined)
                if missing:
                    undefined[f"[{state}] {name}"] = missing
        self.assertEqual(undefined, {},
                         "页面引用了 token 源里没有定义的变量（浏览器会静默继承）："
                         f"{undefined}")

    def test_every_page_carries_the_one_stylesheet(self):
        """The sheet is inlined, so a page cannot render without it or with half."""
        sheet_prefix = workbench_ui_style.STYLE[:200]
        for state, rendered in self.pages.items():
            for name, page in rendered.items():
                self.assertIn("<style>", page, f"[{state}] {name}")
                self.assertIn(sheet_prefix, page, f"[{state}] {name} 的样式表不是同一份")

    def test_every_page_carries_the_dark_block_and_the_layer_order(self):
        """亮/暗两主题 is a matrix column; a page without the dark block has one theme."""
        for state, rendered in self.pages.items():
            for name, page in rendered.items():
                self.assertIn("@media (prefers-color-scheme: dark)", page,
                              f"[{state}] {name} 没有暗色块")
                self.assertIn(workbench_ui_tokens.LAYERS.strip(), page,
                              f"[{state}] {name} 没有五层声明")
                self.assertIn("color-scheme: light dark", page, f"[{state}] {name}")


class TheDetailPagesAreInTheMatrix(unittest.TestCase):
    """P0 regression (QA 7394862082): the pattern-route pages used to be excluded.

    ``ENTRIES`` holds exact routes, so a matrix built from it walked the two list
    pages and never the two **detail** pages — the pages W3 and W7 exist for. The
    failure mode is the one this file is about: a green suite over a smaller set
    than it claims. These cases pin the set itself, so a later refactor cannot
    quietly shrink the walkthrough back to thirteen.
    """

    @classmethod
    def setUpClass(cls):
        cls.pages = walkthrough()

    def test_both_pattern_routes_have_a_detail_page_in_the_matrix(self):
        for name in DETAIL_PAGES:
            for state in STATES:
                self.assertIn(name, self.pages[state], f"[{state}] 少了 {name}")

    def test_the_matrix_is_larger_than_the_exact_route_list(self):
        """The count is the claim: 「全站」 must mean more than ``ENTRIES``."""
        exact = set(pages())
        for state in STATES:
            self.assertGreaterEqual(len(self.pages[state]), len(exact) + 2, state)

    def test_a_detail_page_carries_its_own_rows_not_the_list_page(self):
        """Rendering the detail renderer, not re-rendering the list page.

        ``/projects`` points its ``render`` column at ``render_projects``. A
        matrix that called ``registry.render_page("projects")`` twice would satisfy
        「a page exists for that name」 while never reading the detail page at all —
        exactly the hole QA found.
        """
        detail = self.pages["populated"]["project-detail"]
        listing = self.pages["populated"]["projects"]
        self.assertNotEqual(detail, listing)
        self.assertIn("项目 demo", detail)
        self.assertNotIn("项目 demo", listing)

    def test_the_detail_pages_use_the_same_shape_rule_the_handler_does(self):
        """The names this file hard-codes must still be routes the handler serves.

        ``detail_pages`` spells ``demo`` and a question id because the registry
        carries no row for them. Pinned here so renaming the pattern route leaves a
        red case instead of a matrix that renders a name nobody can reach.
        """
        self.assertIsNotNone(workbench_ui_paths.project_name("/projects/demo"))
        self.assertIsNotNone(
            workbench_ui_paths.question_id(f"/questions/{QUESTION['id']}"))


class TheRuleLayerOperationsHaveAPage(unittest.TestCase):
    """判据 1b: the four #179 operations are visible, and say how to run them."""

    #: The four operations #179 added. Each is a ``<section aria-labelledby>``
    #: whose id is ``<operation>-<tag>`` (``workbench_ui_config_forms.form``), so
    #: the marker is read from the page rather than assumed — the field *names*
    #: (``repo_root``, ``file``) are the operation's own, not the section's.
    OPERATIONS = ("charter_repo_root_update", "charter_project_root_update",
                  "rules_import", "config_import")

    @classmethod
    def setUpClass(cls):
        cls.pages = walkthrough()

    def _page(self) -> str:
        return self.pages["populated"]["config-write"]

    def _section(self, operation: str) -> str:
        """The operation's own ``<section>``, up to the next one.

        Sliced rather than searched in the whole page: the checklist table names
        the same operations in a cell, so a page-wide ``assertIn`` would pass for
        an operation that has no form left.
        """
        head = f'aria-labelledby="{operation}-'
        start = self._page().index(head)
        end = self._page().find('<section class="block"', start + len(head))
        return self._page()[start:end if end != -1 else None]

    def test_each_operation_is_visible_on_the_write_page(self):
        page = self._page()
        for operation in self.OPERATIONS:
            self.assertIn(f'aria-labelledby="{operation}-', page,
                          f"{operation} 在 /config/write 上没有段落")

    def test_each_operation_offers_a_copyable_preview_then_apply(self):
        """The confirm step is a command, because a plain form cannot set the CSRF header.

        ``preview`` is where the diff is read; ``apply`` is the second half of the
        same call. A section that printed only one of them would be a write path a
        person has to guess at.
        """
        for operation in self.OPERATIONS:
            section = self._section(operation)
            self.assertIn(f"{operation}/preview.json", section, operation)
            self.assertIn("<code>apply</code>", section, operation)
            self.assertIn('"confirm": true', section, operation)

    def test_the_rule_import_says_it_writes_two_layers_only(self):
        """The export never carries the global layer, and the page must say so.

        A person importing a package needs to know the global layer is not in it
        before they trust the result — the refusal ``global_layer_refused`` exists
        for the opposite case, and a section that stayed silent would leave that
        refusal reading as a bug.
        """
        self.assertIn("只导两层", self._section("rules_import"))
        self.assertIn("全局层随包分发", self._page())

    def test_the_two_root_writes_name_a_layer_rather_than_a_free_path(self):
        """判据 1b's visibility half: each root write says which layer it sets."""
        for operation, label in (("charter_repo_root_update", "工作仓层根"),
                                 ("charter_project_root_update", "项目层根")):
            section = self._section(operation)
            self.assertIn(label, section, operation)
            self.assertIn("绝对路径", section, operation)

    def test_every_operation_still_on_the_page_carries_a_restart_badge(self):
        """Ruling B: every writable field says whether a change needs a restart.

        Read from the page, not the planner: the badge is what a person sees, and
        a field that lost its badge renders as a label with no consequence stated.
        """
        from super_agent.workbench_ui_config_page import IMPORT_LABELS, OPERATION_LABELS

        for operation in (*OPERATION_LABELS, *IMPORT_LABELS):
            section = self._section(operation)
            self.assertIn('class="state ', section, operation)


if __name__ == "__main__":
    unittest.main()
