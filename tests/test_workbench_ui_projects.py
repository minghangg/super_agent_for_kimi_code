"""The project view (#148): A1–A3 plus the four criteria the dispatch names.

Every case runs through the **production entry points** — a real socket, the
real route table, the real allowlist and ledger readers — because the failures
this unit is judged on are the ones a unit test of a render function cannot see:

1. **GET writes nothing** — the whole tree's ``(mtime_ns, size)`` is identical
   after every page was fetched (``TestNoWrites``);
2. **an untrustworthy ledger shows no number** — a torn or missing
   ``index.json`` renders a red box and never ``0`` (``TestRefusal``);
3. **empty is not normal** — a project the ledger has never mentioned says
   「无记录」, and a blank cell is a failure (``TestEmptyIsNotNormal``);
4. **no second token, no second host check** — the project routes answer 401
   without the token and 421 for a foreign ``Host``, which is only possible if
   they sit behind the same guards (``TestReuseOfM3``).

Plus the two things a project page must not do: invent a limit the engine does
not enforce (``max_active_writers``), and let a crafted URL become a filename.

Run: ``python -m pytest tests/test_workbench_ui_projects.py -q``
"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import (
    agent_config,
    workbench_root,
    workbench_ui_projects,
    workbench_ui_projects_page,
    workbench_ui_serve,
    workbench_ui_view,
)

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "alpha": {"repo": "owner/alpha", "cwd": ".", "mode": "assist",
                  "creation_mode": "pm_created", "issues": [1, 2],
                  "actions": ["collect"], "roles": ["worker", "qa"]},
        "beta": {"repo": "owner/beta", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [],
                 "actions": ["collect"], "roles": ["worker"]},
    },
}


def assignment(aid: str, *, repo="owner/alpha", issue=1, role="worker",
               status="working", key="", updated="2026-11-29T08:00:00+00:00"):
    return {
        "id": aid, "thread": f"{repo}#{issue}", "issue": issue, "role": role,
        "sid": "session_00000000-0000-0000-0000-000000000000",
        "session_key": key, "status": status, "input_comment_id": None,
        "delivery_comment_id": None, "delivery_cids": [], "delivery_marker": "",
        "matched_by": "", "created_at": updated, "updated_at": updated,
        "archived_at": "", "tombstone": {},
    }


LEDGER = {
    "version": 1,
    "assignments": {
        "asg_1_worker_1": assignment("asg_1_worker_1", key="wk-alpha-1"),
        "asg_2_worker_1": assignment("asg_2_worker_1", issue=2, key="wk-alpha-2"),
        "asg_3_qa_1": assignment("asg_3_qa_1", issue=3, role="qa",
                                 status="waiting_review", key="qa-alpha-3"),
        "asg_4_worker_1": assignment("asg_4_worker_1", issue=4,
                                     status="waiting_requirement",
                                     key="wk-alpha-4"),
        "asg_5_worker_1": assignment("asg_5_worker_1", issue=5,
                                     status="completed"),
        "asg_6_worker_1": assignment("asg_6_worker_1", issue=6,
                                     status="cancelled"),
        "asg_7_worker_1": assignment("asg_7_worker_1", issue=7,
                                     status="blocked"),
        "asg_8_worker_1": assignment("asg_8_worker_1", repo="owner/gamma",
                                     issue=8, key="wk-gamma-8"),
    },
}


class _Workbench(unittest.TestCase):
    """A scratch workbench plus a bound server; nothing touches the real one."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash",
                     "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        self.write_ledger(LEDGER)
        self._saved = {key: os.environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def write_ledger(self, payload, name: str = "index.json") -> None:
        (self.root / "data" / name).write_text(json.dumps(payload), encoding="utf-8")

    def inspection(self) -> dict:
        return workbench_ui_view.inspect(self.root)

    def summary(self) -> dict:
        return workbench_ui_projects.projects(self.inspection())

    def row(self, name: str) -> dict:
        return next(item for item in self.summary()["projects"]
                    if item["name"] == name)

    def tree(self) -> dict:
        out = {}
        for path in sorted(self.root.rglob("*")):
            stat = path.stat()
            out[path.relative_to(self.root).as_posix()] = (stat.st_mtime_ns,
                                                           stat.st_size)
        return out

    def serve(self, *, token: str = "tok-148-abcdefghij"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=self.inspection)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, *, token: str | None = None,
            host: str | None = None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        request = urllib.request.Request(url)
        if host is not None:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class TestA1ProjectList(_Workbench):
    """A1: every configured project, with in-flight count and stage counts."""

    def test_every_listed_project_gets_a_row(self):
        names = [row["name"] for row in self.summary()["projects"]]
        self.assertEqual(names, ["alpha", "beta"])

    def test_the_row_carries_the_allowlist_fields(self):
        row = self.row("alpha")
        self.assertEqual(row["repo"], "owner/alpha")
        self.assertEqual(row["mode"], "assist")
        self.assertEqual(row["declared_issues"], 2)

    def test_in_flight_counts_non_terminal_assignments(self):
        """Five live records for alpha: 2 working, 1 review, 1 need, 1 blocked."""
        self.assertEqual(self.row("alpha")["in_flight"], 5)

    def test_stage_counts_are_split_as_a3_asks(self):
        stages = self.row("alpha")["stages"]
        self.assertEqual(stages["working"], 2)
        self.assertEqual(stages["等 QA"], 1)
        self.assertEqual(stages["等需求"], 1)
        self.assertEqual(stages["待关单"], 0)

    def test_a_state_outside_the_four_buckets_is_still_counted(self):
        """``blocked`` is non-terminal, so it must not vanish from the total."""
        row = self.row("alpha")
        self.assertEqual(row["other"], 1)
        self.assertEqual(sum(row["stages"].values()) + row["other"],
                         row["in_flight"])

    def test_terminal_records_are_counted_but_not_in_flight(self):
        row = self.row("alpha")
        self.assertEqual(row["total"], 7)
        self.assertEqual(row["in_flight"], 5)

    def test_last_activity_is_the_newest_stamp(self):
        self.write_ledger({"assignments": {
            "asg_1_worker_1": assignment("asg_1_worker_1",
                                         updated="2026-11-20T01:00:00+00:00"),
            "asg_2_worker_1": assignment("asg_2_worker_1", issue=2,
                                         updated="2026-11-25T01:00:00+00:00"),
        }})
        self.assertEqual(self.row("alpha")["last_activity_at"],
                         "2026-11-25T01:00:00+00:00")

    def test_records_of_an_unlisted_repository_are_reported_not_dropped(self):
        """A silent drop is how a project's counts stop adding up."""
        summary = self.summary()
        self.assertEqual(summary["unattributed"], 1)
        page = workbench_ui_projects_page.render_projects(summary)
        self.assertIn("不指向任何已列项目", page)


class TestA2Detail(_Workbench):
    """A2: one project's assignments, non-terminal first, with ``session_key``."""

    def detail(self, name="alpha") -> dict:
        return workbench_ui_projects.detail(self.inspection(), name)

    def test_active_lists_only_non_terminal(self):
        view = self.detail()
        self.assertEqual(len(view["active"]), 5)
        self.assertTrue(all(rec["status"] not in ("completed", "cancelled")
                            for rec in view["active"]))

    def test_terminal_is_folded_out_of_the_active_list(self):
        view = self.detail()
        self.assertEqual(len(view["terminal"]), 2)
        statuses = {rec["status"] for rec in view["terminal"]}
        self.assertEqual(statuses, {"completed", "cancelled"})

    def test_the_session_key_is_published_per_row(self):
        """A2 asks for ``session_key``; a row without one says so explicitly."""
        view = self.detail()
        keys = {rec["id"]: rec["session_key"] for rec in view["active"]}
        self.assertEqual(keys["asg_1_worker_1"], "wk-alpha-1")
        self.assertEqual(keys["asg_3_qa_1"], "qa-alpha-3")
        page = workbench_ui_projects_page.render_project(view, "alpha")
        self.assertIn("<code>wk-alpha-1</code>", page)
        self.assertIn("未绑定会话", page, "缺 session_key 要明写，不能留空")

    def test_rows_are_newest_first(self):
        self.write_ledger({"assignments": {
            "asg_1_worker_1": assignment("asg_1_worker_1",
                                         updated="2026-11-20T01:00:00+00:00"),
            "asg_2_worker_1": assignment("asg_2_worker_1", issue=2,
                                         updated="2026-11-25T01:00:00+00:00"),
        }})
        view = self.detail()
        self.assertEqual([rec["id"] for rec in view["active"]],
                         ["asg_2_worker_1", "asg_1_worker_1"])

    def test_an_unknown_project_is_refused_by_name(self):
        view = self.detail("nope")
        self.assertFalse(view["ok"])
        self.assertEqual(view["code"], "project_unknown")
        self.assertIn("alpha", view["errors"][0])

    def test_an_unknown_state_is_shown_separately_not_dropped(self):
        self.write_ledger({"assignments": {
            "asg_1_worker_1": assignment("asg_1_worker_1", status="teleported"),
        }})
        view = self.detail()
        self.assertEqual(len(view["unknown_state"]), 1)
        self.assertEqual(view["active"], [])
        page = workbench_ui_projects_page.render_project(view, "alpha")
        self.assertIn("未知状态", page)


class TestA3StageLinks(_Workbench):
    """A3: the stage numbers are on the list page and lead to the detail page."""

    def test_the_list_page_prints_the_four_stage_columns(self):
        page = workbench_ui_projects_page.render_projects(self.summary())
        for label in workbench_ui_projects_page.STAGE_COLUMNS:
            self.assertIn(f"<th scope=\"col\">{label}</th>", page)

    def test_the_list_page_links_each_project(self):
        page = workbench_ui_projects_page.render_projects(self.summary())
        self.assertIn('href="/projects/alpha"', page)
        self.assertIn('href="/projects/beta"', page)


class TestRefusal(_Workbench):
    """Criterion 2: an untrustworthy ledger shows a reason, never a ``0``."""

    def test_a_torn_index_renders_a_red_box_and_no_zero(self):
        (self.root / "data" / "index.json").write_text("{not json", encoding="utf-8")
        summary = self.summary()
        self.assertFalse(summary["ledger"]["ok"])
        self.assertIn("读不出", summary["ledger"]["problem"])
        for row in summary["projects"]:
            self.assertIsNone(row["in_flight"], "读不到时不许给数")
            self.assertIsNone(row["total"])
        page = workbench_ui_projects_page.render_projects(summary)
        self.assertIn('role="alert"', page)
        self.assertIn("读取失败，不显示计数", page)
        self.assertNotIn("<td>0</td>", page)

    def test_a_missing_index_is_reported_as_missing(self):
        (self.root / "data" / "index.json").unlink()
        summary = self.summary()
        self.assertFalse(summary["ledger"]["ok"])
        self.assertEqual(summary["ledger"]["code"], "index_missing")
        self.assertIsNone(summary["unattributed"])

    def test_an_index_without_the_assignments_table_is_refused(self):
        """A missing key is a document we do not understand, not "no work"."""
        self.write_ledger({"version": 1})
        summary = self.summary()
        self.assertFalse(summary["ledger"]["ok"])
        self.assertEqual(summary["ledger"]["code"], "index_shape")

    def test_an_index_that_is_a_list_is_refused(self):
        self.write_ledger([1, 2, 3])
        self.assertEqual(self.summary()["ledger"]["code"], "index_shape")

    def test_the_detail_page_refuses_too(self):
        (self.root / "data" / "index.json").write_text("", encoding="utf-8")
        view = workbench_ui_projects.detail(self.inspection(), "alpha")
        self.assertTrue(view["ok"], "项目本身仍存在，只是台账读不到")
        self.assertEqual(view["active"], [])
        page = workbench_ui_projects_page.render_project(view, "alpha")
        self.assertIn('role="alert"', page)
        self.assertIn("台账读不到", page)

    def test_a_refused_allowlist_is_not_zero_projects(self):
        (self.root / "allowlist.json").write_text("{broken", encoding="utf-8")
        summary = self.summary()
        self.assertFalse(summary["listed"]["ok"])
        page = workbench_ui_projects_page.render_projects(summary)
        self.assertIn('role="alert"', page)
        self.assertIn("0 个项目", page, "要明说这不是「0 个项目」")


class TestEmptyIsNotNormal(_Workbench):
    """Criterion 3: zero records is a stated fact, not a blank cell."""

    def test_a_project_with_no_records_says_so(self):
        row = self.row("beta")
        self.assertTrue(row["no_records"])
        self.assertEqual(row["in_flight"], 0)
        page = workbench_ui_projects_page.render_projects(self.summary())
        self.assertIn("无记录", page)

    def test_the_detail_page_says_no_records_rather_than_nothing(self):
        view = workbench_ui_projects.detail(self.inspection(), "beta")
        page = workbench_ui_projects_page.render_project(view, "beta")
        self.assertIn("无记录", page)

    def test_an_empty_ledger_is_a_fact_not_a_failure(self):
        """An ``assignments: {}`` table is readable: every project has no work."""
        self.write_ledger({"assignments": {}})
        summary = self.summary()
        self.assertTrue(summary["ledger"]["ok"])
        self.assertEqual(summary["ledger"]["total"], 0)
        self.assertTrue(all(row["no_records"] for row in summary["projects"]))


class TestNoWrites(_Workbench):
    """Criterion 1: the whole tree is byte-identical after every page."""

    def test_criterion_1_get_on_every_project_page_writes_nothing(self):
        server, token = self.serve()
        before = self.tree()
        for path in ("/projects", "/projects/alpha", "/projects/beta",
                     "/api/projects.json", "/projects/nope"):
            status, _body = self.get(server, path, token=token)
            self.assertIn(status, (200, 404), path)
        after = self.tree()
        self.assertEqual(before, after,
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(after) ^ set(before))))

    def test_the_project_view_does_not_touch_the_last_good_copy(self):
        last_good = self.root / "allowlist.json.last-good"
        self.assertFalse(last_good.exists())
        server, token = self.serve()
        self.get(server, "/projects", token=token)
        self.assertFalse(last_good.exists(),
                         "GET 触发了 allowlist 的 last-good 写入")


class TestReuseOfM3(_Workbench):
    """Criterion 4: the project routes sit behind the existing token and guard."""

    def test_criterion_4_without_the_token_the_project_page_is_401(self):
        server, _ = self.serve()
        for path in ("/projects", "/projects/alpha", "/api/projects.json"):
            status, body = self.get(server, path)
            self.assertEqual(status, 401, path)
            self.assertNotIn("owner/alpha", body)

    def test_criterion_4_a_foreign_host_is_421_on_the_project_page(self):
        server, token = self.serve()
        status, body = self.get(server, "/projects", token=token,
                                host="evil.example:80")
        self.assertEqual(status, 421, body)

    def test_the_api_path_answers_401_as_json_not_html(self):
        server, _ = self.serve()
        status, body = self.get(server, "/api/projects.json")
        self.assertEqual(status, 401)
        self.assertNotIn("<html", body)

    def test_a_writing_verb_on_the_project_page_is_405(self):
        server, token = self.serve()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/projects?t={token}",
            data=b"{}", method="POST")
        try:
            urllib.request.urlopen(request, timeout=10)
            self.fail("POST 不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)


class TestRoutes(_Workbench):
    """Criterion 6: a crafted URL never becomes a filename."""

    def test_the_project_routes_answer(self):
        server, token = self.serve()
        status, body = self.get(server, "/projects", token=token)
        self.assertEqual(status, 200)
        self.assertIn("owner/alpha", body)
        status, body = self.get(server, "/projects/alpha", token=token)
        self.assertEqual(status, 200)
        self.assertIn("wk-alpha-1", body)
        status, body = self.get(server, "/api/projects.json", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["projects"]), 2)

    def test_an_unknown_project_is_404(self):
        server, token = self.serve()
        status, body = self.get(server, "/projects/nope", token=token)
        self.assertEqual(status, 404, body)
        self.assertIn("allowlist 里没有项目", body)

    def test_a_traversal_project_name_is_404(self):
        server, token = self.serve()
        for path in ("/projects/../../config/agent.json",
                     "/projects/%2e%2e/%2e%2e/config/agent.json",
                     "/projects/..%2fconfig%2fagent.json",
                     "/projects/./alpha"):
            status, _body = self.get(server, path, token=token)
            self.assertEqual(status, 404, path)

    def test_a_traversal_project_name_never_reaches_the_filesystem(self):
        self.assertIsNone(workbench_ui_serve._project_name("/projects/a/b"))
        self.assertIsNone(workbench_ui_serve._project_name("/projects/../x"))
        self.assertEqual(workbench_ui_serve._project_name("/projects/alpha"),
                         "alpha")

    def test_the_404_body_names_the_new_routes(self):
        server, token = self.serve()
        status, body = self.get(server, "/nope", token=token)
        self.assertEqual(status, 404)
        self.assertIn("/projects", body)
        self.assertIn("/api/projects.json", body)


class TestAllowlistLocation(_Workbench):
    """The page must read the *declared* project table, not a guess (#148).

    The live workbench declares ``github.allowlist_file`` as an absolute path
    outside its root. Reading ``<root>/allowlist.json`` unconditionally made the
    page show a different project table from the one the engine enforces — two
    answers about one deployment, which is the failure this service exists to
    prevent. Found by the counterexample run, not by a render test.
    """

    def declare(self, value: str) -> None:
        doc = dict(AGENT_DOC)
        doc["github"] = {"token_env": "GITHUB_TOKEN",
                         "token_file": "auth/github.env",
                         "allowlist_file": value}
        (self.root / "config" / "agent.json").write_text(
            json.dumps(doc), encoding="utf-8")
        agent_config._reset_cache()

    def test_a_declared_absolute_allowlist_outside_the_root_is_read(self):
        outside = Path(self._tmp.name) / "elsewhere"
        outside.mkdir()
        other = {"schema_version": 1,
                 "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                 "projects": {"gamma": {"repo": "owner/gamma", "cwd": ".",
                                        "mode": "observe",
                                        "creation_mode": "pm_created"}}}
        (outside / "allowlist.json").write_text(json.dumps(other), encoding="utf-8")
        self.declare(str(outside / "allowlist.json"))
        summary = self.summary()
        self.assertTrue(summary["listed"]["ok"])
        self.assertEqual([row["name"] for row in summary["projects"]], ["gamma"])

    def test_a_relative_allowlist_resolves_against_the_root(self):
        """Not the process cwd: a server started elsewhere must read the same file."""
        self.declare("allowlist.json")
        summary = self.summary()
        self.assertTrue(summary["listed"]["ok"])
        self.assertEqual([row["name"] for row in summary["projects"]],
                         ["alpha", "beta"])

    def test_a_declared_allowlist_that_does_not_exist_is_a_refusal(self):
        self.declare("missing.json")
        summary = self.summary()
        self.assertFalse(summary["listed"]["ok"])
        self.assertIn("不存在", summary["listed"]["problem"])
        page = workbench_ui_projects_page.render_projects(summary)
        self.assertIn('role="alert"', page)

    def test_the_declared_path_is_reported_relative_to_the_root(self):
        summary = self.summary()
        self.assertTrue(summary["listed"]["ok"])
        self.assertNotIn(str(self.root), summary["listed"]["path"])


class TestPageRules(_Workbench):
    """The markup rules the other pages are held to, applied here too."""

    def pages(self) -> dict:
        summary = self.summary()
        return {
            "projects": workbench_ui_projects_page.render_projects(summary),
            "detail": workbench_ui_projects_page.render_project(
                workbench_ui_projects.detail(self.inspection(), "alpha"), "alpha"),
        }

    def test_every_page_is_a_document_with_one_h1(self):
        for name, page in self.pages().items():
            self.assertIn('<html lang="zh-CN">', page, name)
            self.assertEqual(page.count("<h1>"), 1, name)

    def test_every_table_has_a_caption(self):
        for name, page in self.pages().items():
            self.assertEqual(page.count("<table>"), page.count("<caption>"), name)

    def test_no_external_asset_is_referenced(self):
        for name, page in self.pages().items():
            self.assertNotIn("<script", page, name)
            self.assertNotIn("https://", page, name)

    def test_the_nav_marks_the_project_page_current(self):
        page = self.pages()["projects"]
        self.assertIn('<a href="/projects" aria-current="page">', page)

    def test_a_hostile_session_key_is_escaped(self):
        self.write_ledger({"assignments": {
            "asg_1_worker_1": assignment(
                "asg_1_worker_1", key="<script>alert(1)</script>"),
        }})
        page = workbench_ui_projects_page.render_project(
            workbench_ui_projects.detail(self.inspection(), "alpha"), "alpha")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_the_page_does_not_publish_max_active_writers(self):
        """The engine normalises it away, so showing it would show a dead limit."""
        page = self.pages()["projects"]
        self.assertNotIn("max_active_writers", page)
        summary = self.summary()
        self.assertNotIn("max_active_writers", json.dumps(summary, default=str))

    def test_an_unparsable_timestamp_is_shown_as_itself(self):
        self.write_ledger({"assignments": {
            "asg_1_worker_1": assignment("asg_1_worker_1", updated="not-a-date"),
        }})
        page = workbench_ui_projects_page.render_project(
            workbench_ui_projects.detail(self.inspection(), "alpha"), "alpha")
        self.assertIn("not-a-date", page)


if __name__ == "__main__":
    unittest.main()
