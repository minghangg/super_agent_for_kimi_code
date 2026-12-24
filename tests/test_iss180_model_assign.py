"""L1 tests for #180: the model-assignment page and its two write operations.

The issue's four hard criteria, one test class each, plus the two rules the
dependency (#162) forces:

1. a global role edit lands in ``model_profiles.json`` and goes through
   preview -> confirm -> rollback (the whole transaction, not a planner test);
2. a project override is what the dispatcher resolves -- ``--project A`` answers
   the override, ``--project B`` still answers the global row. Measured through
   ``pick_worker_model.main``, i.e. the command a PM actually runs, because a
   planner test would not show that the written shape is readable;
3. the dropdowns come from the catalog the dispatcher validates against, and an
   unreadable catalog degrades to text with a reason instead of an empty list;
4. each row says when the change takes effect (next dispatch, not now).

The two forced rules:

* ``worker`` has no project dimension (user ruling 2026-10-31, kept by #162). The
   page prints the rotation read-only and both writers refuse a worker profile
   with a sentence, rather than writing a key no reader opens;
* 「继承全局」 is a layer, not a copied value — a cell that inherits and a cell
   that overrides the same value must still read differently.

Run: ``python -m pytest tests/test_iss180_model_assign.py -q``
"""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

import kimi_config_support

from super_agent import workbench_config_models as models_mod
from super_agent import workbench_config_table as models
from super_agent import workbench_ui_config_models as section
from super_agent import workbench_ui_config_page as page_mod
from super_agent import workbench_ui_serve as serve
from super_agent import workbench_ui_view as view
from tests import iss180_support as support

TOKEN = "tok-180-model"


class _Base(unittest.TestCase):
    def setUp(self):
        self.root, self._tmp = support.root_with_table()
        self.profiles = self.root / "config" / "model_profiles.json"
        # #209 B: the dropdowns and the catalog sentence are read from
        # ``~/.kimi-code/config.toml``. Pinning a fixture keeps a case about the
        # *page* from answering "this machine has no models" on a CI runner.
        self._kimi_config = kimi_config_support.set_up(self.root)
        self.addCleanup(kimi_config_support.tear_down, self._kimi_config)
        self.server, _token = serve.make_server(
            token=TOKEN, inspect=lambda: view.inspect(self.root))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self._tmp.cleanup)

    # ------------------------------------------------------------------ helpers
    def doc(self) -> dict:
        return json.loads((self.root / "config" / "agent.json").read_text("utf-8"))

    def table(self) -> dict:
        return json.loads(self.profiles.read_text("utf-8"))

    def tree(self) -> dict:
        out = {}
        for path in sorted(self.root.rglob("*")):
            stat = path.lstat()
            out[path.relative_to(self.root).as_posix()] = (stat.st_mtime_ns,
                                                           stat.st_size)
        return out

    def post(self, path: str, body) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.server.server_address[1]}{path}?t={TOKEN}"
        request = urllib.request.Request(
            url, data=json.dumps(body).encode(), method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-SAFKC-WRITE", "1")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def preview(self, operation: str, body: dict):
        return self.post(f"/api/config/{operation}/preview.json", body)

    def apply(self, operation: str, body: dict):
        return self.post(f"/api/config/{operation}/apply.json", body)


class GlobalEdit(_Base):
    """判据 1: a global role edit, through the whole three-gate transaction."""

    def test_the_global_edit_lands_in_the_table(self):
        status, out = self.apply("model_update",
                                 {"role": "qa", "model": "new-qa",
                                  "effort": "medium", "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["evidence"]["target"], "config/model_profiles.json")
        self.assertEqual(self.table()["profiles"]["qa"],
                         {"model": "new-qa", "effort": "medium"})

    def test_a_preview_writes_nothing(self):
        before = self.tree()
        status, out = self.preview("model_update",
                                   {"role": "qa", "model": "new-qa",
                                    "effort": "medium"})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertEqual(before, self.tree(), "preview 写了工作台目录")

    def test_a_missing_confirm_changes_no_byte(self):
        before = self.profiles.read_bytes()
        status, out = self.apply("model_update",
                                 {"role": "qa", "model": "new-qa",
                                  "effort": "medium"})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "confirm_required")
        self.assertEqual(before, self.profiles.read_bytes())

    def test_the_diff_names_the_changed_field(self):
        _status, out = self.preview("model_update",
                                    {"role": "qa", "model": "new-qa",
                                     "effort": "medium"})
        paths = {row["path"] for row in out["evidence"]["rows"]}
        self.assertIn("profiles.qa.model", paths)


class ProjectOverride(_Base):
    """判据 2: the override is what the dispatcher resolves, per project."""

    def _pick(self, *flags: str) -> tuple[int, str, str]:
        from iss162_support import cmd

        return cmd(*flags)

    def test_the_override_reaches_the_dispatcher(self):
        status, out = self.apply("model_update",
                                 {"role": "qa", "project": "alpha",
                                  "model": "alpha-qa", "effort": "low",
                                  "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.table()["projects"]["alpha"]["profiles"]["qa"],
                         {"model": "alpha-qa", "effort": "low"})

        # The command a PM runs. ``--project alpha`` answers the override; with
        # no project the global row answers; ``beta`` inherits that same row.
        from iss162_support import isolated_table

        with isolated_table(self.table()):
            rc, raw, _err = self._pick("--profile", "qa", "--project", "alpha",
                                       "--json")
            self.assertEqual(rc, 0, raw)
            got = json.loads(raw)
            self.assertEqual((got["model"], got["source"]), ("alpha-qa", "project"))
            rc, raw, _err = self._pick("--profile", "qa", "--project", "beta",
                                       "--json")
            self.assertEqual(rc, 0, raw)
            got = json.loads(raw)
            self.assertEqual((got["model"], got["source"]), ("global-qa", "role"))
            rc, raw, _err = self._pick("--profile", "qa", "--json")
            self.assertEqual((json.loads(raw)["model"], json.loads(raw)["source"]),
                             ("global-qa", "config"))

    def test_a_first_project_write_promotes_the_schema(self):
        self.profiles.write_text(json.dumps({**support.TABLE, "schema_version": 1}),
                                 encoding="utf-8")
        self.apply("model_update",
                   {"role": "qa", "project": "alpha", "model": "alpha-qa",
                    "effort": "low", "confirm": True})
        self.assertEqual(self.table()["schema_version"], 2,
                         "写了 projects 层却仍自称 schema 1")

    def test_clearing_the_override_returns_to_the_global_row(self):
        self.apply("model_update",
                   {"role": "qa", "project": "alpha", "model": "alpha-qa",
                    "effort": "low", "confirm": True})
        status, out = self.apply("model_project_clear",
                                 {"project": "alpha", "role": "qa",
                                  "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        # The project stays declared (an undeclared key makes ``--project alpha``
        # raise), but it carries no profile any more.
        self.assertEqual(self.table()["projects"]["alpha"], {})
        self.assertEqual(out["evidence"]["restart"], "next_dispatch")

    def test_clearing_a_cell_that_is_not_overridden_is_refused(self):
        before = self.profiles.read_bytes()
        status, out = self.apply("model_project_clear",
                                 {"project": "beta", "role": "qa",
                                  "confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "not_overridden")
        self.assertEqual(before, self.profiles.read_bytes())

    def test_a_missing_table_is_created_not_refused(self):
        self.profiles.unlink()
        status, out = self.apply("model_update",
                                 {"role": "qa", "model": "new-qa",
                                  "effort": "high", "confirm": True})
        self.assertEqual(status, 200, out)
        written = self.table()
        self.assertEqual(written["profiles"]["qa"]["model"], "new-qa")
        self.assertTrue(written["rotation"], "新表必须带非空 rotation，否则整表判坏")


class WorkerIsNotAProfile(_Base):
    """The ruling #162 keeps: workers run the rotation, and it is not per project."""

    def test_a_worker_profile_is_refused_with_the_reason(self):
        for body in ({"role": "worker", "model": "m", "effort": "high"},
                     {"role": "worker", "project": "alpha", "model": "m",
                      "effort": "high"}):
            status, out = self.apply("model_update", {**body, "confirm": True})
            self.assertEqual(status, 400, out)
            self.assertEqual(out["code"], "worker_not_a_profile")
            self.assertIn("rotation", " ".join(out["errors"]))
        self.assertEqual(self.table(), support.TABLE, "被拒绝的写入改了文件")

    def test_the_rotation_is_shown_read_only(self):
        data = page_mod.view(view.inspect(self.root))["model_matrix"]
        self.assertEqual([r["model"] for r in data["rotation"]],
                         ["cb-deepseek-v4.1-flash"])
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        self.assertIn("全局轮换可用 model_rotation_update 修改",
                      page.replace("&lt;", "<"))
        self.assertNotIn("轮换不分项目", page.replace("&lt;", "<"))


class InheritanceIsALayer(_Base):
    """判据: 「继承全局」 must not be a copied value."""

    def test_an_inherited_cell_and_an_override_read_differently(self):
        self.apply("model_update",
                   {"role": "qa", "project": "alpha", "model": "global-qa",
                    "effort": "high", "confirm": True})
        data = models.matrix(self.root, self.doc(), ["alpha", "beta"])
        cells = {(row["project"], row["role"]): row for row in data["project_rows"]}
        self.assertEqual(cells[("alpha", "qa")]["layer"], "override")
        self.assertEqual(cells[("beta", "qa")]["layer"], "global")
        # Same model, different layer: the page must say so.
        self.assertEqual(cells[("alpha", "qa")]["model"],
                         cells[("beta", "qa")]["model"])
        page = section.render(data)
        self.assertIn("（继承全局）", page)
        self.assertIn("项目覆盖", page)

    def test_an_undeclared_role_reads_as_builtin(self):
        # A table that **has** a projects layer, listing another project: ``alpha``
        # is undeclared and the explicit flag is refused (#162 判据 5). A table
        # with no layer at all falls back instead (#3).
        self.profiles.write_text(json.dumps({
            **support.TABLE,
            "projects": {"gamma": {"profiles": {}}},
        }), encoding="utf-8")
        data = models.matrix(self.root, self.doc(), ["alpha"])
        cells = {(row["project"], row["role"]): row for row in data["project_rows"]}
        cell = cells[("alpha", "steward")]
        self.assertTrue(cell["model"])
        # ``alpha`` is in the allowlist but not declared in the table, so the
        # cell reports **both** facts: which layer would answer, and that the
        # explicit flag is refused until the project is declared (QA r2 P1-1).
        self.assertEqual(cell["layer"], "undeclared")
        self.assertEqual(cell["inherits_from"], "builtin")
        self.assertFalse(cell["declared"])

    def test_a_project_only_in_the_table_is_still_shown(self):
        self.profiles.write_text(json.dumps({
            **support.TABLE,
            "projects": {"gamma": {"profiles": {"qa": {"model": "g",
                                                       "effort": "low"}}}}},
        ), encoding="utf-8")
        data = models.matrix(self.root, self.doc(), ["alpha"])
        self.assertIn("gamma", data["project_names"])


class CatalogChoices(unittest.TestCase):
    """判据 3: the dropdowns are the dispatcher's own catalog."""

    def setUp(self):
        self.root, self._tmp = support.root_with_table()
        self.addCleanup(self._tmp.cleanup)
        # #209 B: ``load_catalog`` reads ``~/.kimi-code/config.toml``; without a
        # pin the dropdown cases answer "no models" on a machine that has none.
        saved = kimi_config_support.set_up(self.root)
        self.addCleanup(kimi_config_support.tear_down, saved)

    def page_data(self) -> dict:
        return page_mod.view(view.inspect(self.root))

    def test_the_choices_are_the_catalog(self):
        from super_agent import dispatch_cli

        catalog = dispatch_cli.load_catalog()
        got = section.choices(catalog)
        self.assertEqual(got["model"], list(catalog.aliases))
        expected = []
        for alias in catalog.aliases:
            for effort in catalog.efforts_of(alias):
                if effort not in expected:
                    expected.append(effort)
        self.assertEqual(got["effort"], expected)

    def test_an_unreadable_catalog_answers_the_reason_not_a_guess(self):
        """#180 QA P1-2: the failure must carry a sentence, not just emptiness.

        An empty answer with no reason is indistinguishable from "this machine
        has no models" — the #148 rule the rest of the page already follows.
        """
        got = section.choices(object())
        self.assertNotIn("model", got)
        self.assertIn("形状不对", got["problem"])

    def test_the_page_renders_a_select_for_the_model_field(self):
        page = page_mod.render(self.page_data())
        section = page.split('name="model"', 1)[0].rsplit("<section", 1)[-1]
        self.assertIn('<select id="model_update-M3-model"', section,
                      "model 字段仍是文本框")
        self.assertNotIn("<select", page.split('name="trash_root"', 1)[0]
                         .rsplit("<section", 1)[-1])

    def test_an_unreadable_catalog_degrades_to_text_with_a_reason(self):
        """The whole page path, with the catalog read failing for real.

        Patching ``load_catalog`` rather than editing the view dict: ``choosable``
        and the section's sentence are both derived at view time, so a case that
        edited only one of them would prove the renderer works on a state the
        page cannot actually be in.
        """
        from unittest import mock

        from super_agent import dispatch_cli

        with mock.patch.object(dispatch_cli, "load_catalog",
                               side_effect=OSError("config.toml 不在")):
            data = page_mod.view(view.inspect(self.root))
        page = page_mod.render(data)
        self.assertIn("config.toml 不在", page)
        prefix = page.split('name="model"', 1)[0].rsplit("<section", 1)[-1]
        self.assertNotIn('<select id="model_update-M3-model"', prefix,
                         "清单读不出时 model 仍渲染成下拉（等于空列表）")


class RestartClass(_Base):
    """判据 4: every model row says when the change takes effect."""

    def test_both_operations_declare_next_dispatch(self):
        for operation in ("model_update", "model_project_clear"):
            _status, out = self.preview(operation, {"role": "qa", "project": "beta"})
            self.assertEqual(out["evidence"]["restart"], "next_dispatch", operation)

    def test_the_badge_is_printed_beside_the_field(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        chunks = [c for c in page.split("<input ")[1:]
                  if 'type="hidden"' not in c.split(">", 1)[0]]
        for chunk in chunks + page.split("<select ")[1:]:
            ident = chunk.split('id="', 1)[1].split('"', 1)[0]
            label = page.split(f'for="{ident}"', 1)[1].split("</label>", 1)[0]
            # The three classes print 「立即生效」/「需重启引擎」/「下次派单起生效」;
            # any of the three satisfies 裁定 B, which asks for a class, not a word.
            self.assertTrue(any(word in label for word in ("生效", "重启")),
                            f"{ident} 的标签没有生效标记")


class RejectedTableIsNotEchoed(_Base):
    """QA r2 P0: the page must never report a model the dispatcher discarded.

    The table below is broken in a role this page does not display (``pm``), which
    is exactly the case the first delivery missed: the reader validated only the
    ``projects`` layer, so a defect elsewhere in the file was invisible here while
    the dispatcher rejected the file whole.
    """

    def _write(self, table: dict) -> None:
        self.profiles.write_text(json.dumps(table), encoding="utf-8")

    def test_a_broken_unrelated_role_rejects_the_whole_table(self):
        self._write({**support.TABLE,
                     "profiles": {"qa": {"model": "QA-REAL", "effort": "high"},
                                  "pm": {"model": "no-effort"}}})
        got = models.read(self.root, self.doc())
        self.assertFalse(got["ok"])
        self.assertFalse(got["accepted"])
        self.assertIn("profiles[pm]", got["problem"])

    def test_the_matrix_shows_the_builtin_default_not_the_dead_file(self):
        self._write({**support.TABLE,
                     "profiles": {"qa": {"model": "QA-REAL", "effort": "high"},
                                  "pm": {"model": "no-effort"}}})
        data = models.matrix(self.root, self.doc(), [])
        rows = {row["role"]: row for row in data["global_rows"]}
        self.assertTrue(data["rejected"])
        self.assertEqual(rows["qa"]["layer"], "builtin")
        self.assertEqual(rows["qa"]["model"],
                         support.TABLE["rotation"][0]["model"])

    def test_the_page_says_the_dispatcher_rejects_it(self):
        self._write({**support.TABLE,
                     "profiles": {"pm": {"model": "no-effort"}}})
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        self.assertIn("派单器**整表拒收**", page.replace("<strong>", "**")
                      .replace("</strong>", "**"))

    def test_a_save_into_a_rejected_table_is_refused(self):
        self._write({**support.TABLE, "schema_version": 3})
        status, out = self.apply("model_update",
                                 {"role": "qa", "model": "new-qa",
                                  "effort": "high", "confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "table_rejected")
        self.assertEqual(self.table()["schema_version"], 3, "被拒的写入改了文件")

    def test_the_page_and_the_dispatcher_agree_on_a_bad_table(self):
        """The criterion itself: the number on the page is the number dispatched."""
        from iss162_support import cmd, isolated_table

        self._write({**support.TABLE,
                     "profiles": {"qa": {"model": "QA-REAL", "effort": "high"},
                                  "pm": {"model": "no-effort"}}})
        shown = {row["role"]: row["model"]
                 for row in models.matrix(self.root, self.doc(), [])["global_rows"]}
        with isolated_table(self.table()):
            rc, raw, _err = cmd("--profile", "qa", "--json")
        self.assertEqual(rc, 0, raw)
        self.assertEqual(shown["qa"], json.loads(raw)["model"],
                         "页面报的模型不是派单器真用的模型")


class RoleFieldPerOperation(_Base):
    """QA r2 P1-1: one shared role list cannot serve two writers."""

    def test_role_update_offers_worker(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        chunk = page.split('id="role_update-R1-role"', 1)[1].split("</select>", 1)[0]
        self.assertIn('value="worker"', chunk,
                      "role_update 接受 worker，下拉却把它丢了")

    def test_model_update_does_not_offer_worker(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        chunk = page.split('id="model_update-M3-role"', 1)[1].split("</select>", 1)[0]
        self.assertNotIn('value="worker"', chunk,
                         "model_update 会拒绝 worker，下拉不该提供它")


class ReasonsHaveTheirOwnChannel(_Base):
    """QA r2 P1-2: three failures, three sentences, three headings."""

    def test_a_broken_project_table_reports_under_its_own_heading(self):
        from unittest import mock

        from super_agent import workbench_config_projects as projects

        with mock.patch.object(projects, "read_project_table",
                               side_effect=OSError("项目表炸了")):
            data = page_mod.view(view.inspect(self.root))
        self.assertEqual(data["model_matrix"]["catalog_problem"], "")
        self.assertIn("项目表炸了", data["model_matrix"]["project_problem"])
        page = page_mod.render(data)
        section = page.split("warn-项目表", 1)[1].split("</section>", 1)[0]
        self.assertIn("项目表炸了", section)

    def test_an_unreadable_catalog_reports_under_the_catalog_heading(self):
        from unittest import mock

        from super_agent import dispatch_cli

        with mock.patch.object(dispatch_cli, "load_catalog",
                               side_effect=OSError("config.toml 不在")):
            data = page_mod.view(view.inspect(self.root))
        self.assertIn("config.toml 不在", data["model_matrix"]["catalog_problem"])
        page = page_mod.render(data)
        section = page.split("warn-模型清单", 1)[1].split("</section>", 1)[0]
        self.assertIn("config.toml 不在", section)


class OneVerdictPerFact(_Base):
    """QA r2 P1-3 / P2: one table, one conclusion, one rendering."""

    def test_the_profile_table_is_named_once(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        self.assertEqual(page.count("config/model_profiles.json"), 1,
                         "同一份画像表给了两处结论")
        self.assertNotIn("（未配置，用内置）", page)

    def test_the_rotation_is_rendered_once(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        self.assertEqual(page.count("worker 轮换"), 1, "轮换表渲染了两遍")

    def test_the_verdict_is_about_the_dispatcher(self):
        page = page_mod.render(page_mod.view(view.inspect(self.root)))
        self.assertIn("派单器是否采纳", page)


class UndeclaredProjectIsNotInheritance(_Base):
    """QA r2 P1-1: a project the table never declares is refused, not inherited.

    The fresh-deployment shape is the one that matters: an allowlist with
    projects, a profile table with no ``projects`` key at all. There the page used
    to print 「（继承全局）」 for every cell while ``--project alpha`` raised
    ``UnknownProject`` — the r1 P0 one level down.
    """

    def setUp(self):
        super().setUp()
        table = json.loads(self.profiles.read_text("utf-8"))
        # #3: a schema 1 table has **no** projects layer, and an explicit
        # ``--project`` falls back to the global role profile. The refusal
        # (#162 判据 5) applies to a table that *has* the layer; shape the
        # fixture as schema 2 with a layer that lists someone else.
        table["projects"] = {"gamma": {"profiles": {}}}
        table["schema_version"] = 2
        self.profiles.write_text(json.dumps(table), encoding="utf-8")

    def cells(self) -> dict:
        data = models.matrix(self.root, self.doc(), ["alpha", "beta"])
        return {(row["project"], row["role"]): row
                for row in data["project_rows"]}

    def test_the_cell_is_marked_undeclared(self):
        cell = self.cells()[("alpha", "qa")]
        self.assertFalse(cell["declared"])
        self.assertEqual(cell["layer"], "undeclared")
        self.assertEqual(cell["inherits_from"], "global")

    def test_a_builtin_fallback_is_also_undeclared(self):
        """Which global layer answers does not matter; being unregistered does."""
        cell = self.cells()[("alpha", "steward")]
        self.assertEqual(cell["layer"], "undeclared")
        self.assertEqual(cell["inherits_from"], "builtin")

    def test_the_page_does_not_say_inherit(self):
        page = section.render(models.matrix(self.root, self.doc(), ["alpha"]))
        row = next(line for line in page.split("<tr>")
                   if ">alpha<" in line and ">qa<" in line)
        self.assertIn("未登记", row)
        self.assertIn("--project 会拒", row)
        self.assertNotIn("（继承全局）", row)

    def test_the_claim_matches_the_dispatcher(self):
        """The cell says 「会拒」; the dispatcher must actually refuse."""
        from iss162_support import cmd, isolated_table

        with isolated_table(self.table()):
            rc, _raw, _err = cmd("--profile", "qa", "--project", "alpha", "--json")
        self.assertEqual(rc, 2, "派单器没拒，页面却说会拒——两边又分叉了")

    def test_declaring_the_project_clears_the_mark(self):
        self.apply("model_update",
                   {"role": "qa", "project": "alpha", "model": "a-qa",
                    "effort": "low", "confirm": True})
        cells = self.cells()
        self.assertTrue(cells[("alpha", "qa")]["declared"])
        self.assertEqual(cells[("alpha", "qa")]["layer"], "override")
        # ``beta`` was declared alongside (the write declares every allowlist
        # project), so it now inherits for real instead of being refused.
        self.assertTrue(cells[("beta", "qa")]["declared"])
        self.assertEqual(cells[("beta", "qa")]["layer"], "global")


class SchemaOneProjectFallsBack(_Base):
    """#3: a schema 1 table has no project layer, so ``--project`` inherits.

    ``table_problem`` accepts a v1 table; ``check_project`` used to refuse any
    explicit ``--project`` against it. The page and the dispatcher must agree:
    the cell reads 「继承全局」 and the dispatch resolves the global role profile
    with a WARN.
    """

    def setUp(self):
        super().setUp()
        table = json.loads(self.profiles.read_text("utf-8"))
        table.pop("projects", None)
        table["schema_version"] = 1
        self.profiles.write_text(json.dumps(table), encoding="utf-8")

    def test_the_cell_is_not_marked_undeclared(self):
        data = models.matrix(self.root, self.doc(), ["alpha"])
        cell = next(row for row in data["project_rows"]
                    if row["project"] == "alpha" and row["role"] == "qa")
        self.assertFalse(cell["declared"])
        self.assertEqual(cell["layer"], "global")

    def test_the_dispatch_resolves_the_global_profile(self):
        from iss162_support import cmd, isolated_table

        with isolated_table(self.table()):
            rc, raw, err = cmd("--profile", "qa", "--project", "alpha", "--json")
        self.assertEqual(rc, 0, err)
        got = json.loads(raw)
        self.assertEqual((got["model"], got["source"]), ("global-qa", "role"))
        self.assertIn("没有覆盖", err)


class UnreadableAllowlistRefusesTheWrite(_Base):
    """QA r2 P1-2: writing the project layer must not narrow the declared set.

    ``allowlist_projects`` used to answer ``[]`` for "cannot be read", so a write
    that meant to declare *every* project declared only the one in the body —
    and every other project went from dispatchable to ``UnknownProject``.
    """

    def test_an_unreadable_project_table_refuses_the_write(self):
        from unittest import mock

        from super_agent import workbench_config_projects as projects

        before = self.profiles.read_bytes()
        with mock.patch.object(projects, "read_project_table",
                               side_effect=OSError("项目表炸了")):
            status, out = self.apply("model_update",
                                     {"role": "qa", "project": "alpha",
                                      "model": "a-qa", "effort": "low",
                                      "confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "project_table_unreadable")
        self.assertIn("项目表炸了", " ".join(out["errors"]))
        self.assertEqual(before, self.profiles.read_bytes(), "被拒的写入改了文件")

    def test_the_reading_side_reports_the_same_failure(self):
        """Both sides answer with a sentence, not with an empty list (fail_loud)."""
        from unittest import mock

        from super_agent import workbench_config_projects as projects
        from super_agent import workbench_ui_config_models as section

        with mock.patch.object(projects, "read_project_table",
                               side_effect=OSError("项目表炸了")):
            names, problem = models_mod.allowlist_projects(self.root, self.doc())
            data = section.view(self.doc(), self.root)
        self.assertEqual(names, [])
        self.assertIn("项目表炸了", problem)
        self.assertIn("项目表炸了", data["project_problem"])

    def test_a_readable_allowlist_declares_every_project(self):
        self.apply("model_update",
                   {"role": "qa", "project": "alpha", "model": "a-qa",
                    "effort": "low", "confirm": True})
        declared = models_mod.table_mod.projects_of(self.table())
        self.assertEqual(sorted(declared), ["alpha", "beta"],
                         "写一个项目时没有把 allowlist 的全部项目一起声明")


if __name__ == "__main__":
    unittest.main()
