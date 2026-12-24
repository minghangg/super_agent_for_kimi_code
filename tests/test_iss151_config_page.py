"""The configuration write page: read rows, forms, and the markup rules (#151).

Why this file exists separately from ``test_iss151_config_write.py``: that one
tests the **service** through HTTP, this one tests the **page** — that every new
row appears, that a failed fetch is a sentence rather than an empty table, and
that the markup keeps the three rules the rest of the page is held to (one
``h1``, a caption per table, no external asset).

The distinction matters because the two fail differently: a service bug writes
the wrong bytes, a page bug renders a confident-looking empty table. The second
is the one nobody notices, which is why the model-list criterion —
「拉取失败 ⇒ 显示原因，不许
显示空列表」 — is a page case here.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import assert_page_invariants

from super_agent import (
    workbench_ui_config_page as page_mod,
)
from super_agent import (
    workbench_ui_registry as registry,
)
from super_agent import (
    workbench_ui_view as view,
)


def _tree(root: Path) -> None:
    (root / "config").mkdir(parents=True)
    for name in ("data", "state", "handoff", "archive", "backups", "trash", "auth"):
        (root / name).mkdir()


AGENT = {"schema_version": 1, "paths": {"state_dir": "data"}}
ALLOWLIST = {"schema_version": 1,
             "defaults": {"mode": "observe", "creation_mode": "pm_created"},
             "projects": {"demo": {"repo": "owner/demo", "cwd": "."}}}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        _tree(self.root)
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        self.addCleanup(self._tmp.cleanup)

    def data(self) -> dict:
        return page_mod.view(view.inspect(self.root))

    def render(self) -> str:
        return page_mod.render(self.data())


class TestMarkup(_Base):
    """The three rules every page of this service is held to."""

    def test_one_h1_and_no_script(self):
        # ``check_lang=False``: the original three checks here were one ``h1``,
        # no ``<script``, no ``https://``. The page does carry ``lang``, but a
        # merge may not add a rule this file never asserted (QA P2-3).
        assert_page_invariants(self, {"config": self.render()}, check_lang=False)

    def test_the_skip_link_precedes_the_nav(self):
        page = self.render()
        self.assertIn('href="#content"', page)
        self.assertLess(page.index('href="#content"'), page.index("<nav"))

    def test_it_is_registered_as_one_row(self):
        row = registry.find("path", "/config/write")
        self.assertIsNotNone(row)
        self.assertEqual(row.api, "/api/config/write.json")
        self.assertTrue(callable(registry.resolve(row.view)))
        self.assertTrue(callable(registry.resolve(row.render)))


class TestRows(_Base):
    """Every display #151 asks for reaches the page."""

    def test_the_four_ports_are_shown_with_their_keys(self):
        page = self.render()
        for value in ("58800", "58731", "58732", "58733"):
            self.assertIn(value, page)
        self.assertIn("bus.port", page)
        self.assertIn("workbench_ui.port", page)

    def test_the_paths_show_which_follow_the_root(self):
        data = self.data()
        by_name = {row["name"]: row for row in data["paths"]}
        self.assertTrue(by_name["state_dir"]["derived_from_root"])
        self.assertFalse(by_name["workbench_root"]["derived_from_root"])

    def test_the_trash_row_names_its_source(self):
        data = self.data()
        self.assertEqual(data["trash"]["source"], "default")
        self.assertEqual(Path(data["trash"]["path"]), self.root / "trash")

    def test_the_thresholds_come_from_the_config_with_the_default_beside(self):
        from super_agent import ctx_gate_thresholds, decide_watch

        values = {row["name"]: row["value"]
                  for row in self.data()["thresholds"]["rows"]}
        self.assertEqual(values["oneshot_refuse"],
                         ctx_gate_thresholds.DEFAULTS["oneshot_refuse"])
        self.assertEqual(values["max_per_day"], decide_watch.DELIVERY_MAX_PER_DAY)
        rows = self.data()["thresholds"]["rows"]
        self.assertTrue(all(row["editable"] for row in rows
                            if row["group"] == "ctx_gate"),
                        "ctx_gate 六项由 ctx_gate_update 可写")
        self.assertFalse([row for row in rows
                          if row["group"] != "ctx_gate" and row["editable"]])

    def test_a_configured_threshold_shows_as_configured(self):
        (self.root / "config" / "agent.json").write_text(json.dumps(
            {**AGENT, "ctx_gate": {"thresholds": {"oneshot_refuse": 0.2}}}),
            encoding="utf-8")
        rows = {row["name"]: row for row in self.data()["thresholds"]["rows"]}
        self.assertEqual(rows["oneshot_refuse"]["value"], 0.2)
        self.assertEqual(rows["oneshot_refuse"]["source"], "配置")
        self.assertEqual(rows["oneshot_refuse"]["default"], 0.35)
        self.assertEqual(rows["refuse"]["source"], "默认")

    def test_an_illegal_threshold_shows_the_default_and_the_reason(self):
        (self.root / "config" / "agent.json").write_text(json.dumps(
            {**AGENT, "ctx_gate": {"thresholds": {"refuse": 1.5}}}),
            encoding="utf-8")
        rows = {row["name"]: row for row in self.data()["thresholds"]["rows"]}
        self.assertEqual(rows["refuse"]["value"], 0.60)
        self.assertEqual(rows["refuse"]["source"], "默认")
        self.assertIn("refuse=1.5", rows["refuse"]["problem"])

    def test_a_crossed_pair_is_not_reported_as_configured(self):
        """The whole section fell back, so no row may claim source=配置 (QA P1-2)."""
        from super_agent import ctx_gate_thresholds

        (self.root / "config" / "agent.json").write_text(json.dumps(
            {**AGENT, "ctx_gate": {"thresholds": {"refuse": 0.80,
                                                 "handoff": 0.70}}}),
            encoding="utf-8")
        rows = {row["name"]: row for row in self.data()["thresholds"]["rows"]}
        for name in ("refuse", "handoff"):
            self.assertEqual(rows[name]["value"],
                             ctx_gate_thresholds.DEFAULTS[name])
            self.assertEqual(rows[name]["source"], "默认", name)
            self.assertIn("整节回退默认值", rows[name]["problem"])
        self.assertEqual(rows["force_hard"]["source"], "默认")

    def test_the_charters_are_listed_from_the_directory(self):
        data = self.data()["charters"]
        self.assertTrue(data["ok"])
        names = {row["name"] for row in data["rows"]}
        self.assertIn("session_contract", names)
        self.assertIn("worker", names)
        self.assertIn("只读", data["note"])

    def test_the_auth_inventory_has_no_contents(self):
        (self.root / "auth" / "github.env").write_text("X=1\n", encoding="utf-8")
        data = self.data()["auth"]
        self.assertTrue(data["ok"])
        names = [row["name"] for row in data["rows"]]
        self.assertIn("github.env", names)
        self.assertIn("不显示内容", data["note"])

    def test_the_permission_matrix_names_the_roles_and_actions(self):
        data = self.data()["permissions"]
        roles = {row["role"] for row in data["rows"]}
        self.assertIn("supervisor", roles)
        self.assertIn("worker", roles)
        self.assertTrue(data["actions"])
        self.assertIn("只读", data["note"])


class TestHonestFailures(_Base):
    """An unreadable source is a sentence, never an empty table."""

    def test_a_failed_catalog_shows_the_reason(self):
        """拉取失败 ⇒ 显示原因，不许显示空列表 (the #148 rule)."""
        from super_agent import workbench_ui_config_view as cv

        out = cv.models({}, root=self.root, catalog=object())
        self.assertFalse(out["available"]["ok"])
        self.assertIn("形状不对", out["available"]["problem"])
        page = page_mod.render({**self.data(), "models": out})
        self.assertIn("形状不对", page)

    def test_a_missing_bin_is_warned_not_shown_empty(self):
        agent = dict(AGENT)
        agent["paths"] = {"state_dir": "data", "trash_root": str(self.root / "gone")}
        (self.root / "config" / "agent.json").write_text(
            json.dumps(agent), encoding="utf-8")
        page = self.render()
        self.assertIn("不存在", page)

    def test_a_missing_ledger_is_a_sentence(self):
        page = self.render()
        self.assertIn("找不到 ledger.jsonl", page)

    def test_an_unreadable_document_refuses_the_page(self):
        (self.root / "config" / "agent.json").write_text("{oops", encoding="utf-8")
        data = self.data()
        page = page_mod.render({**data, "ok": False,
                                "errors": ["配置读不出"]})
        self.assertIn("未能读取", page)


class TestForms(_Base):
    """Every writable operation is offered, and the confirm step is explicit."""

    def test_every_service_operation_appears(self):
        from super_agent import workbench_config_service as service
        from super_agent import workbench_ui_write as write_mod

        page = self.render()
        for operation in service.OPERATIONS:
            self.assertIn(f"{operation}", page)
            self.assertIn(f"/api/config/{operation}/preview.json", write_mod.paths())

    def test_the_confirm_step_names_the_header_and_the_body(self):
        page = self.render()
        self.assertIn("X-SAFKC-WRITE", page)
        self.assertIn('"confirm": true', page)
        # The page completes without JavaScript: a real POST form per operation,
        # a hidden CSRF field, and the preview -> confirm route it posts to.
        self.assertIn('<form method="post" action="/config/write/', page)
        self.assertIn('action="/config/write/project_add/preview"', page)
        self.assertIn('name="csrf"', page)
        self.assertIn('action="/config/export/config_export"', page)
        self.assertNotIn("<script", page.lower())

    def test_removed_read_only_port_and_rotation_wording_stays_gone(self):
        page = self.render()
        self.assertNotIn("端口是只读行", page)
        self.assertNotIn("轮换不分项目（只读）", page)
        self.assertNotIn("轮换不分项目，本页只读", page)
        self.assertIn("engine_update", page)
        self.assertIn("model_rotation_update", page)

    def test_no_form_carries_a_credential_field(self):
        page = self.render()
        self.assertNotIn('name="token"', page)
        self.assertNotIn("password", page.lower())

    def test_every_field_is_labelled(self):
        """A visible input without a label is invisible to a screen reader."""
        page = self.render()
        for chunk in page.split("<input ")[1:]:
            if 'type="hidden"' in chunk.split(">", 1)[0]:
                continue
            ident = chunk.split('id="', 1)[1].split('"', 1)[0]
            self.assertIn(f'for="{ident}"', page, f"{ident} 没有 label")


if __name__ == "__main__":
    unittest.main()


class TestQaReturn(_Base):
    """The QA round's page-level P1/P2 cases (cid 7279524697)."""

    def test_p1_1_every_writable_field_carries_a_restart_marker(self):
        """裁定 B: 每个可写字段**旁**必须有「改后需重启／立即生效」。

        Counted against the inputs, not against the page's word count: a badge
        elsewhere on the page satisfies a ``count`` and says nothing beside the
        field the operator is about to change.
        """
        page = self.render()
        inputs = [chunk for chunk in page.split("<input ")[1:]
                  if 'type="hidden"' not in chunk.split(">", 1)[0]]
        self.assertGreaterEqual(len(inputs), 9, "可写字段少于 9 个操作")
        for chunk in inputs:
            ident = chunk.split('id="', 1)[1].split('"', 1)[0]
            label = page.split(f'for="{ident}"', 1)[1].split("</label>", 1)[0]
            self.assertTrue(
                any(word in label for word in ("重启", "立即生效", "生效")),
                f"{ident} 的标签没有重启标记：{label[:80]}")

    def test_p1_4_the_matrix_distinguishes_roles(self):
        rows = self.data()["permissions"]["rows"]
        self.assertGreaterEqual(len(rows), 10)
        distinct = {tuple(row["actions"]) for row in rows}
        self.assertGreater(len(distinct), 1,
                           "十个角色的动作集完全一样：矩阵答不了谁能建单")
        by_role = {row["role"]: set(row["actions"]) for row in rows}
        self.assertIn("create", by_role["supervisor"])
        self.assertNotIn("create", by_role["worker"])
        self.assertIn("comment", by_role["worker"])

    def test_p1_4_the_matrix_comes_from_the_cli_policy(self):
        from super_agent import issue_cli, role_config

        table = role_config.load()
        policy = issue_cli._policy(table)
        rows = {row["role"]: set(row["actions"])
                for row in self.data()["permissions"]["rows"]}
        for action, allowed in policy.items():
            for symbol in table.symbols():
                self.assertEqual(symbol in allowed, action in rows[symbol],
                                 f"{symbol}/{action} 与 --do 的门不一致")

    def test_p2_2_derived_from_root_is_measured(self):
        agent = dict(AGENT)
        agent["paths"] = {"state_dir": "data",
                          "engine_state_dir": str(Path(self._tmp.name) / "elsewhere")}
        (self.root / "config" / "agent.json").write_text(
            json.dumps(agent), encoding="utf-8")
        rows = {row["name"]: row for row in self.data()["paths"]}
        self.assertTrue(rows["state_dir"]["derived_from_root"], "相对值应随根")
        self.assertFalse(rows["engine_state_dir"]["derived_from_root"],
                         "根外的绝对路径不该标成随根")
