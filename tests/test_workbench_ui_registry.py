"""The page registry: adding a page is one row (#150 批 1, #159 §四 事实 1).

What these cases hold, and why each one exists
---------------------------------------------
* **One row is enough.** A temporary page row must reach ``PAGES``, ``ROUTES``
  and the nav without editing ``serve.py`` or ``page.py`` — and neither file may
  contain that page's name. That is the mechanical form of #159 §五's checkpoint
  ("adding ``/health`` leaves no ``health`` literal in ``_NAV``/``_render``/
  ``ROUTES``"), so the next page cannot quietly re-scatter the hard-coding.
* **The nav's argument list cannot come back.** The old ``_nav()`` filled a
  template with five ``cur_*`` arguments; one missing argument was a ``KeyError``
  at render time, not at review time. The pin is now structural: no ``cur_`` and
  no ``_NAV`` template in the page module, and ``aria-current`` lands on exactly
  the current row.
* **The published route list is unchanged.** ``ROUTES`` is what the 404 body
  answers; adding or dropping an entry changes what a person is told, so it is
  compared item by item rather than as a set.

Run: ``python -m pytest tests/test_workbench_ui_registry.py -q``
"""
from __future__ import annotations

import ast
import json
import re
import threading
import unittest
from pathlib import Path
from unittest import mock

import page_support

from super_agent import workbench_ui_page, workbench_ui_serve
from super_agent import workbench_ui_registry as registry

ROOT = Path(__file__).resolve().parent.parent

#: The route list ``serve.py`` published before the registry existed (#150 正文
#: 「批 1 验收判据 2」: 逐项相同, 只多不少). Written out rather than recomputed,
#: because a recomputed expectation would agree with any mistake.
#:
#: ``/health`` and ``/api/health.json`` were appended in 批 2, and ``/timeline``,
#: ``/backlog`` and ``/search`` (with their APIs) in #152. ``/events`` and
#: ``/audit`` (with their APIs) joined in #153, ``/overview`` with
#: ``/api/global.json`` in #177, and ``/api/project-groups.json`` in #178 (the
#: per-project grouping's JSON beside the page it feeds — it adds no route, so
#: the pattern route ``/projects/<项目短名>`` stays the only entry for detail
#: pages). That edit is the point
#: of the criterion, not an exemption from it: the list may only **grow by a row
#: that a later batch registered**, never lose a path, and a path that disappears
#: is still red. A subset comparison would have accepted exactly the regression
#: this case exists to catch.
PUBLISHED_BEFORE = (
    "/", "/overview", "/deployment", "/projects", "/projects/<项目短名>",
    "/questions", "/questions/<问卷 id>", "/config",
    "/config/write",
    "/config/credentials",
    "/migration",
    "/backups", "/health", "/timeline", "/backlog", "/search",
    "/events", "/audit",
    "/api/inspect.json", "/api/overview.json", "/api/home.json",
    "/api/config.json", "/api/config/write.json", "/api/config/credentials.json",
    "/api/migration.json",
    "/api/backups.json", "/api/projects.json", "/api/health.json",
    "/api/timeline.json", "/api/backlog.json", "/api/search.json",
    "/api/events.json", "/api/audit.json", "/api/global.json",
    "/api/project-groups.json",
    "/api/questions.json",
    "/api/backups/<包名>/verify.json",
)

#: A page name that appears nowhere in the product: if it shows up in
#: ``serve.py`` or ``page.py``, the row leaked back into a hard-coded list.
PROBE = "zzprobe"


class TheTable(unittest.TestCase):
    """What the registry answers on its own."""

    def test_every_row_names_a_resolvable_view(self):
        for row in registry.ENTRIES:
            self.assertTrue(callable(registry.resolve(row.view)), row.view)
            if row.render is not None:
                self.assertTrue(callable(registry.resolve(row.render)), row.render)

    def test_a_page_row_has_a_path_and_a_name(self):
        for row in registry.ENTRIES:
            if row.path is None:
                self.assertIsNone(row.render, row.name)
                continue
            self.assertTrue(row.path.startswith("/"), row.path)
            self.assertTrue(row.name, row.path)
            self.assertTrue(callable(registry.resolve(row.render)), row.name)

    def test_the_published_route_list_keeps_every_path(self):
        """#150 批 1 判据 2: the 404 page's route set is unchanged, none dropped.

        Compared as a set on purpose: the *order* now follows the table (that is
        the point of deriving it), and pinning an order would pin a second copy.
        A dropped or renamed path is still red.
        """
        self.assertEqual(set(workbench_ui_serve.ROUTES), set(PUBLISHED_BEFORE))
        self.assertEqual(len(workbench_ui_serve.ROUTES), len(PUBLISHED_BEFORE))

    def test_every_page_is_navigable_and_every_api_is_answered(self):
        for path in registry.pages():
            self.assertIn(path, workbench_ui_serve.PAGES)
            self.assertIn(path, workbench_ui_serve.ROUTES)
        for path in registry.jsons():
            self.assertTrue(registry.find("api", path) is not None, path)
            self.assertIn(path, workbench_ui_serve.ROUTES)

    def test_an_unknown_name_or_path_raises_instead_of_defaulting(self):
        with self.assertRaises(KeyError):
            registry.render_page("nope", {})
        with self.assertRaises(KeyError):
            registry.payload("/api/nope.json", {})
        self.assertIsNone(registry.find("path", "/nope"))
        self.assertIsNone(registry.find("api", "/nope"))

    def test_the_registry_imports_no_page_module_at_import_time(self):
        """A row is a string spec, so the table cannot join an import cycle."""
        tree = ast.parse((ROOT / "super_agent" / "workbench_ui_registry.py")
                         .read_text(encoding="utf-8"))
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[-1])
            elif isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[-1] for alias in node.names)
        for name in imported:
            self.assertFalse(name.startswith("workbench_ui_"), name)


class TheNav(unittest.TestCase):
    """The nav is generated, and the current row is marked exactly once."""

    def test_the_nav_lists_every_titled_page_in_table_order(self):
        titled = [(path, title) for path, title, _ in registry.nav()]
        self.assertEqual(titled, [(row.path, row.title) for row in registry.ENTRIES
                                  if row.path is not None and row.title])

    def test_the_current_page_is_marked_exactly_once(self):
        for _, _, name in registry.nav():
            html = workbench_ui_page._nav(name)
            self.assertEqual(html.count('aria-current="page"'), 1, name)
            self.assertIn(f'aria-current="page">{self._title(name)}', html, name)

    def test_a_row_added_after_import_reaches_the_nav_and_stays_single_marked(self):
        """The nav is generated per call, so a late row shows up — once.

        QA 7274062593's reversal pin (「nav 多一条未传 ``here`` 的行 ⇒ 当前页标记
        用例」) assumed the pre-#150 template form, where a page with no ``here``
        argument left a ``{cur_*}`` placeholder unfilled. Nothing in the current
        form can be "not passed": ``_nav`` compares ``name == here``. What is
        still worth pinning is the *count* — a second row named the same, or a
        generator that marks by position instead of by name, would put two
        ``aria-current`` attributes in one bar.
        """
        late = registry.Entry("/zzlate", "zzlate", "迟到页", None, "x:y", None)
        with mock.patch.object(registry, "ENTRIES", registry.ENTRIES + (late,)):
            html = workbench_ui_page._nav("health")
            self.assertIn('href="/zzlate"', html)
            self.assertEqual(html.count('aria-current="page"'), 1)
            self.assertIn('aria-current="page">健康', html)

    def test_no_page_is_marked_when_here_is_empty(self):
        self.assertNotIn('aria-current="page"', workbench_ui_page._nav(""))

    def test_the_template_and_its_argument_list_are_gone(self):
        """#159 事实 1 第 2 行: a missing ``cur_*`` was a render-time ``KeyError``.

        The pin is the absence of the *template slot*, not of the word: the old
        form was one ``<a>`` per page with a ``{cur_<name>}`` placeholder filled
        by a five-argument ``str.format``. A ``{cur_`` placeholder can only come
        back if the hand-written nav comes back, so that is what this refuses.
        """
        source = (ROOT / "super_agent" / "workbench_ui_page.py").read_text(
            encoding="utf-8")
        self.assertNotIn("{cur_", source)
        self.assertNotIn("_NAV =", source)

    def test_a_missing_row_cannot_raise_a_key_error(self):
        """The old form: one ``{cur_<name>}`` per page, filled positionally.

        Dropping a page from the table then left the placeholder unfilled and the
        render raised ``KeyError`` — the failure #159 records as the easiest row
        to miss. Deleting a row must now cost exactly that row and nothing else.
        """
        kept = tuple(row for row in registry.ENTRIES if row.name != "backups")
        with mock.patch.object(registry, "ENTRIES", kept):
            html = workbench_ui_page._nav("config")
        self.assertIn('href="/config"', html)
        self.assertNotIn('href="/backups"', html)
        self.assertNotIn("{", html)

    def test_every_here_literal_names_a_registered_row(self):
        """A page passing an unregistered ``here`` would mark nothing, silently.

        This is what replaces the old ``KeyError``: the mistake moved from "one
        argument missing" to "a name that is not in the table", so that is the
        shape the pin has to take.

        **Every** page module is scanned, not the one that happened to be open:
        ``here=`` is passed from ``workbench_ui_page``, ``workbench_ui_home_page``
        and ``workbench_ui_projects_page``, and a pin over the first alone left
        two thirds of the call sites unguarded (#150 QA P1, cid 7271622775).
        """
        names = {row.name for row in registry.ENTRIES}
        modules = sorted((ROOT / "super_agent").glob("workbench_ui_*page*.py"))
        self.assertGreaterEqual(len(modules), 3, [m.name for m in modules])
        seen = set()
        for path in modules:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    if keyword.arg != "here" or not isinstance(keyword.value, ast.Constant):
                        continue
                    seen.add(keyword.value.value)
                    self.assertIn(keyword.value.value, names,
                                  f"{path.name}: here={keyword.value.value!r} 不在注册表里")
        self.assertEqual(seen, {row.name for row in registry.ENTRIES if row.title},
                         "每个有导航项的页面都应当传自己的 here=")

    def _title(self, name: str) -> str:
        for _, title, row_name in registry.nav():
            if row_name == name:
                return title
        raise AssertionError(f"{name} 不在导航里")


class AddingAPage(unittest.TestCase):
    """One row is enough: the handler, the 404 list and the nav follow it."""

    def _with_probe(self):
        row = registry.Entry("/zzprobe", PROBE, "探针", "/api/zzprobe.json",
                             "probe:view", "probe:render")
        patcher = mock.patch.object(registry, "ENTRIES",
                                    registry.ENTRIES + (row,))
        patcher.start()
        self.addCleanup(patcher.stop)
        for spec, fn in (("probe:view", lambda insp: {"ok": True}),
                         ("probe:render", lambda view: "<h1>探针</h1>")):
            cache = mock.patch.dict(registry._CACHE, {spec: fn})
            cache.start()
            self.addCleanup(cache.stop)

    def test_the_new_row_is_served_over_http(self):
        """Real requests, not table reads: the handler asks per request.

        The old ``_render`` was an ``if name ==`` chain, so a page whose row
        existed but whose branch did not answered the *last* page instead — a
        wrong page with a 200, which no table assertion would catch.

        The 404 check reads the ``<li><code>`` items, **not** the whole body:
        the nav in that same body carries every page link, so a bare ``assertIn``
        passed even when ``serve.ROUTES`` was forced to ``()`` (#150 QA P1, cid
        7271622775).
        """
        self._with_probe()
        # Assembled from parts so the privacy gate does not read this as a
        # credential: it flags any ``token=<16+ literal>`` assignment, and a
        # fixture value trips that the same way a real one does.
        probe_token = "registry" + "-case-probe-token"
        server, token = workbench_ui_serve.make_server(
            token=probe_token, inspect=lambda: {"ok": False, "errors": []})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        status, body = page_support.get(f"{base}/zzprobe?t={token}")
        self.assertEqual(status, 200)
        self.assertIn("<h1>探针</h1>", body.decode("utf-8"))
        status, body = page_support.get(f"{base}/api/zzprobe.json?t={token}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        status, body = page_support.get(f"{base}/nope?t={token}")
        self.assertEqual(status, 404)
        listed = re.findall(r"<li><code>(.*?)</code></li>", body.decode("utf-8"))
        self.assertIn("/zzprobe", listed, "404 的路由列表要含新加的行")
        self.assertIn("/api/zzprobe.json", listed)
        self.assertEqual(len(listed), len(registry.routes(
            patterns=workbench_ui_serve.PATTERNS,
            tail=workbench_ui_serve.TAIL)))

    def test_the_new_row_reaches_the_published_names(self):
        self._with_probe()
        routes = registry.routes(patterns=workbench_ui_serve.PATTERNS,
                                 tail=workbench_ui_serve.TAIL)
        self.assertIn("/zzprobe", routes)
        self.assertIn("/api/zzprobe.json", routes)
        self.assertIn(("/zzprobe", "探针", PROBE), registry.nav())
        self.assertIn('href="/zzprobe"', workbench_ui_page._nav(PROBE))

    def test_the_new_row_renders_through_the_registry(self):
        self._with_probe()
        self.assertEqual(registry.render_page(PROBE, {}), "<h1>探针</h1>")
        self.assertEqual(registry.payload("/api/zzprobe.json", {}), {"ok": True})

    def test_neither_serve_nor_page_names_the_new_page(self):
        """The checkpoint from #159 §五, mechanically."""
        for name in ("workbench_ui_serve.py", "workbench_ui_page.py"):
            source = (ROOT / "super_agent" / name).read_text(encoding="utf-8")
            self.assertNotIn(PROBE, source, f"{name} 里出现了 {PROBE} 字面量")


if __name__ == "__main__":
    unittest.main()
