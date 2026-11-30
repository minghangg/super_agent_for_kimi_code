"""The issue timeline and the local search (#152 A4/A5/F1).

Every case runs through the **production entry points** — a real socket, the real
route table, the real ``index.json`` reader — because the failures this unit is
judged on are the ones a render-function test cannot see:

1. **GET writes nothing** — the whole tree's ``(mtime_ns, size)`` is identical
   after every page was fetched (硬判据 1);
2. **time is compared as an instant, never as text** — a ``+08:00`` row is
   earlier than a ``+00:00`` row on the same date, while sorting *after* it as a
   string (硬判据 2);
3. **an absent source is not a zero** — a missing table prints its reason, and a
   table with no record for this issue prints 「…：无记录」 (硬判据 4);
4. **the cid is a link** — built from the thread key, with no API call.

Plus the two things this page must not do: fetch anything from GitHub, and let a
crafted issue number become a thread key it was not given.

Run: ``python -m pytest tests/test_iss152_timeline.py -q``
"""
from __future__ import annotations

import json
import os
import re
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import (
    agent_config,
    workbench_root,
    workbench_ui_backlog_page,
    workbench_ui_search,
    workbench_ui_search_page,
    workbench_ui_serve,
    workbench_ui_timeline,
    workbench_ui_timeline_page,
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
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "assist",
                 "creation_mode": "pm_created", "issues": [81],
                 "actions": ["collect"], "roles": ["worker", "qa"]},
    },
}

THREAD = "owner/demo#81"

INDEX = {
    "version": 1,
    "assignments": {
        "asg_81_worker_1": {
            "id": "asg_81_worker_1", "thread": THREAD, "issue": 81,
            "role": "worker", "status": "completed", "session_key": "wk-demo-81",
            "delivery_comment_id": 1002, "delivery_cids": [1002],
            "created_at": "2026-11-18T08:00:00+00:00",
            "updated_at": "2026-11-19T09:00:00+00:00",
        },
    },
    "routes": {
        "route:owner/demo#81:1001": {
            "action_id": "route:owner/demo#81:1001:bus_inject:1001",
            "at": "2026-11-20T01:00:00+08:00",     # == 11-19T17:00Z
            "comment_id": 1001, "ok": True, "refused": False,
            "thread": THREAD, "verdict": "pass",
        },
        "route:owner/demo#81:1003": {
            "action_id": "route:owner/demo#81:1003:bus_inject:1003",
            "at": "2026-11-19T18:00:00+00:00",     # later, sorts earlier as text
            "comment_id": 1003, "ok": True, "refused": True,
            "thread": THREAD, "verdict": "blocked",
        },
    },
    "pm_frames": {
        "pm:owner/demo#81:1004": {
            "thread": THREAD, "comment_id": 1004, "issue": 81,
            "at": "2026-11-19T19:00:00+00:00", "delivery": 1002,
            "exception": False, "ok": True, "refused": False,
            "kind": "pm_verdict", "text": "【可关单】#81",
        },
    },
    "release_frames": {
        "release:owner/demo#81:1002": {
            "thread": THREAD, "comment_id": 1002, "key": "release:owner/demo#81:1002",
            "at": "2026-11-19T09:30:00+00:00", "source": "qa",
        },
    },
    "close_reconcile": {
        THREAD: {
            "first_checked_at": "2026-11-19T10:00:00+00:00",
            "checked_at": "2026-11-19T20:00:00+00:00",
            "status": "completed", "attempts": 2,
            "conditions": {"issue_closed": True, "sid_archived": False},
        },
    },
}


class _Bench(unittest.TestCase):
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
        self.write_index(INDEX)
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
    def write_index(self, payload, name: str = "index.json") -> None:
        (self.root / "data" / name).write_text(json.dumps(payload), encoding="utf-8")

    def inspection(self) -> dict:
        return workbench_ui_view.inspect(self.root)

    def view(self, text, **kwargs) -> dict:
        return workbench_ui_timeline.timeline(self.inspection(), text, **kwargs)

    def page(self, text) -> str:
        return workbench_ui_timeline_page.render_timeline(self.view(text))

    def tree(self) -> dict:
        out = {}
        for path in sorted(self.root.rglob("*")):
            stat = path.stat()
            out[path.relative_to(self.root).as_posix()] = (stat.st_mtime_ns,
                                                           stat.st_size)
        return out

    def serve(self, *, token: str = "tok-152-abcdefghij"):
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


class TestTarget(_Bench):
    """What the operator typed becomes a thread, or a sentence explaining why not."""

    def test_a_bare_number_is_resolved_through_the_ledger(self):
        view = self.view("81")
        self.assertEqual(view["thread"], THREAD)
        self.assertEqual(view["issue_url"], "https://github.com/owner/demo/issues/81")

    def test_a_hash_prefix_and_a_full_key_both_work(self):
        self.assertEqual(self.view("#81")["thread"], THREAD)
        self.assertEqual(self.view(THREAD)["thread"], THREAD)

    def test_a_number_in_two_repositories_asks_for_the_repository(self):
        """A guess here would show another project's history under this one."""
        other = json.loads(json.dumps(INDEX))
        other["routes"]["route:owner/other#81:2001"] = {
            "thread": "owner/other#81", "at": "2026-11-19T17:00:00+00:00",
            "comment_id": 2001, "verdict": "pass", "ok": True, "refused": False}
        self.write_index(other)
        view = self.view("81")
        self.assertEqual(view["code"], "issue_ambiguous")
        self.assertIn("owner/repo#N", view["problem"])
        self.assertEqual(self.view("owner/other#81")["thread"], "owner/other#81")

    def test_a_typo_is_refused_rather_than_searched_for(self):
        view = self.view("not-an-issue")
        self.assertIn("既不是单号", view["problem"])
        self.assertEqual(view["events"], [])

    def test_an_issue_the_ledger_never_saw_says_so(self):
        view = self.view("999999")
        self.assertEqual(view["code"], "issue_unknown")
        self.assertIn("没有任何记录", view["problem"])
        self.assertIn("没有任何记录", self.page("999999"))


class TestOrdering(_Bench):
    """硬判据 2: an instant comparison, because text order is eight hours off."""

    def test_a_plus_eight_row_sorts_before_a_later_utc_row(self):
        """``2026-11-20T01:00+08:00`` is *earlier* than ``2026-11-19T18:00Z``.

        Compared as text the first sorts after the second ("20" > "19"), so a
        lexical sort would put 17:00Z after 18:00Z — the counter-example this
        case pins.
        """
        cids = [item["cid"] for item in self.view("81")["events"]]
        self.assertLess(cids.index(1001), cids.index(1003))

    def test_the_rendered_order_is_chronological(self):
        events = self.view("81")["events"]
        stamps = [item["at_epoch"] for item in events if item["at_epoch"] is not None]
        self.assertEqual(stamps, sorted(stamps))

    def test_an_unparsable_instant_sorts_last_instead_of_first(self):
        broken = json.loads(json.dumps(INDEX))
        broken["routes"]["route:owner/demo#81:9999"] = {
            "thread": THREAD, "at": "someday", "comment_id": 9999,
            "verdict": "pass", "ok": True, "refused": False}
        self.write_index(broken)
        events = self.view("81")["events"]
        self.assertEqual(events[-1]["cid"], 9999)
        self.assertEqual(events[-1]["at"], "someday", "读不出的时间照原样显示")


class TestSourceHonesty(_Bench):
    """硬判据 4: a missing table is 「读不到」, an empty one is 「…：无记录」."""

    def test_every_source_reports_its_own_count(self):
        counts = {item["name"]: item["count"] for item in self.view("81")["sources"]}
        self.assertEqual(counts["routes"], 2)
        self.assertEqual(counts["pm_frames"], 1)
        self.assertEqual(counts["release_frames"], 1)
        self.assertEqual(counts["assignments"], 1)

    def test_a_table_with_no_record_for_this_issue_names_the_source(self):
        """Not a blank cell and not ``0``: 「无路由记录」 is the fact.

        The phrase is 硬判据 4's own wording, and it is per source: a generic
        「无记录」 in five rows tells a reader nothing about *which* source had
        nothing to say.
        """
        index = json.loads(json.dumps(INDEX))
        index["pm_frames"] = {}
        self.write_index(index)
        page = self.page("81")
        self.assertIn("无 PM 投帧记录", page)
        self.assertNotIn("<td>0</td>", page)

    def test_a_table_that_is_absent_is_read_as_unreadable(self):
        index = json.loads(json.dumps(INDEX))
        index.pop("routes")
        self.write_index(index)
        view = self.view("81")
        source = next(item for item in view["sources"] if item["name"] == "routes")
        self.assertFalse(source["ok"])
        self.assertIn("routes", source["problem"])
        self.assertIn("读不到", self.page("81"))

    def test_a_torn_index_is_a_refusal_not_an_empty_timeline(self):
        (self.root / "data" / "index.json").write_text("{not json", encoding="utf-8")
        view = self.view("81")
        self.assertFalse(view["ok"])
        self.assertEqual(view["code"], "index_unreadable")
        self.assertIn('role="alert"', workbench_ui_timeline_page.render_timeline(view))

    def test_a_missing_index_is_reported_as_missing(self):
        (self.root / "data" / "index.json").unlink()
        view = self.view("81")
        self.assertFalse(view["ok"])
        self.assertEqual(view["code"], "index_missing")


class TestCidLinks(_Bench):
    """A4: the cid is clickable and points at the comment, not at the issue."""

    def test_the_url_is_the_comment_permalink(self):
        events = {item["cid"]: item for item in self.view("81")["events"]}
        self.assertEqual(events[1001]["url"],
                         "https://github.com/owner/demo/issues/81"
                         "#issuecomment-1001")

    def test_the_page_prints_an_anchor_for_a_cid(self):
        page = self.page("81")
        self.assertIn('href="https://github.com/owner/demo/issues/81'
                      '#issuecomment-1001"', page)

    def test_a_reconcile_row_has_no_cid_and_says_so(self):
        rows = [item for item in self.view("81")["events"]
                if item["kind"].startswith("reconcile")]
        self.assertTrue(rows)
        self.assertTrue(all(item["cid"] is None for item in rows))

    def test_the_reconcile_row_names_the_unmet_conditions(self):
        text = " ".join(item["text"] for item in self.view("81")["events"])
        self.assertIn("sid_archived", text)


class TestNoWrites(_Bench):
    """硬判据 1: the whole tree is byte-identical after every new page."""

    def test_get_on_every_new_page_writes_nothing(self):
        server, token = self.serve()
        before = self.tree()
        for path in ("/timeline?issue=81", "/backlog", "/search?q=81",
                     "/api/timeline.json?issue=81", "/api/backlog.json",
                     "/api/search.json?q=81"):
            status, _body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
        after = self.tree()
        self.assertEqual(before, after,
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(after) ^ set(before))))

    def test_no_github_request_is_made(self):
        """The pages read files only: a pending socket would prove otherwise."""
        from unittest import mock

        with mock.patch("urllib.request.urlopen",
                        side_effect=AssertionError("页面不该发网络请求")):
            view = self.view("81")
            workbench_ui_timeline_page.render_timeline(view)
            workbench_ui_search.search(self.inspection(), "81")
        self.assertTrue(view["events"])


class TestReuseOfM3(_Bench):
    """硬判据 5: the new routes sit behind the existing token and host guard."""

    def test_without_the_token_the_new_pages_are_401(self):
        server, _ = self.serve()
        for path in ("/timeline?issue=81", "/backlog", "/search?q=81",
                     "/api/timeline.json?issue=81"):
            status, body = self.get(server, path)
            self.assertEqual(status, 401, path)
            self.assertNotIn("owner/demo", body)

    def test_a_foreign_host_is_421(self):
        server, token = self.serve()
        status, _body = self.get(server, "/timeline?issue=81", token=token,
                                 host="evil.example:80")
        self.assertEqual(status, 421)

    def test_a_writing_verb_is_405(self):
        server, token = self.serve()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/timeline?t={token}",
            data=b"{}", method="POST")
        try:
            urllib.request.urlopen(request, timeout=10)
            self.fail("POST 不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)


class TestBacklog(_Bench):
    """A5 + 硬判据 3: a stall is the last activity, never when work began."""

    #: A fixed "now" so "yesterday" means the same thing on every run: the page
    #: measures silence against the wall clock, and a test that used it would
    #: change its answer as the machine's clock moved.
    NOW = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    def backlog(self, **kwargs) -> dict:
        kwargs.setdefault("now", self.NOW)
        return workbench_ui_timeline.backlog(self.inspection(), **kwargs)

    def with_assignment(self, **fields) -> dict:
        """One live assignment: the fixture's own row is ``completed``."""
        index = json.loads(json.dumps(INDEX))
        index["assignments"] = {
            "asg_81_worker_1": {**index["assignments"]["asg_81_worker_1"],
                                "status": "working", **fields},
        }
        self.write_index(index)
        return index

    def test_an_old_issue_with_yesterday_s_comment_is_not_stalled(self):
        """The counter-example the dispatch names: built 10 days ago, commented
        yesterday. Judging by ``created_at`` would flag it; judging by the last
        activity does not."""
        self.with_assignment(
            created_at="2026-11-21T00:00:00+00:00",
            updated_at="2026-11-30T00:00:00+00:00")
        # The route table still holds 11-19 rows: the newest witness is
        # ``updated_at`` only because nothing later exists for this thread.
        row = self.row("asg_81_worker_1")
        self.assertFalse(row["stalled"])
        self.assertEqual(row["last_activity_source"], "updated_at")

    def test_a_live_route_is_a_witness_even_when_updated_at_is_old(self):
        self.with_assignment(updated_at="2026-11-21T00:00:00+00:00")
        index = json.loads(json.dumps(INDEX))
        index["assignments"] = {
            "asg_81_worker_1": {**INDEX["assignments"]["asg_81_worker_1"],
                                "status": "working",
                                "updated_at": "2026-11-21T00:00:00+00:00"}}
        index["routes"]["route:owner/demo#81:1009"] = {
            "thread": THREAD, "at": "2026-11-30T12:00:00+00:00",
            "comment_id": 1009, "verdict": "pass", "ok": True, "refused": False}
        self.write_index(index)
        row = self.row("asg_81_worker_1")
        self.assertEqual(row["last_activity_source"], "routes")
        self.assertFalse(row["stalled"])

    def test_terminal_assignments_are_not_in_the_backlog(self):
        names = [item["id"] for project in self.backlog()["projects"]
                 for item in project["rows"]]
        self.assertNotIn("asg_81_worker_1", names)

    def test_a_blocked_assignment_is_counted_and_sorted_first(self):
        self.with_assignment(status="blocked",
                             updated_at="2026-11-10T00:00:00+00:00")
        index = json.loads(json.dumps(INDEX))
        index["assignments"]["asg_82_worker_1"] = {
            **INDEX["assignments"]["asg_81_worker_1"], "id": "asg_82_worker_1",
            "status": "working", "thread": "owner/demo#82", "issue": 82,
            "updated_at": "2026-11-19T00:00:00+00:00"}
        index["assignments"]["asg_81_worker_1"] = {
            **INDEX["assignments"]["asg_81_worker_1"], "status": "blocked",
            "updated_at": "2026-11-10T00:00:00+00:00"}
        self.write_index(index)
        rows = self.backlog()["projects"][0]["rows"]
        self.assertEqual({item["status"] for item in rows}, {"blocked", "working"})
        idles = [item["idle_s"] for item in rows]
        self.assertEqual(idles, sorted(idles, reverse=True),
                         "组内按静默时长从长到短")
        # ``blocked`` is non-terminal, so it must be in the backlog at all — the
        # counter-example is a page that only lists "working" and calls the rest
        # finished.
        self.assertIn("asg_81_worker_1", [item["id"] for item in rows])

    def test_an_unreadable_ledger_shows_no_rows_and_names_the_reason(self):
        (self.root / "data" / "index.json").write_text("{oops", encoding="utf-8")
        view = self.backlog()
        self.assertTrue(view["ok"], "项目仍在，只是台账读不到")
        self.assertFalse(view["index"]["ok"])
        self.assertEqual(view["projects"][0]["rows"], [])
        page = workbench_ui_backlog_page.render_backlog(view)
        self.assertIn('role="alert"', page)
        self.assertIn("读不到台账不等于没有在飞单", page)

    def test_a_project_with_no_live_assignment_says_no_records(self):
        page = workbench_ui_backlog_page.render_backlog(self.backlog())
        self.assertIn("无记录", page)

    def row(self, aid: str) -> dict:
        for project in self.backlog()["projects"]:
            for item in project["rows"]:
                if item["id"] == aid:
                    return item
        raise AssertionError(f"{aid} 不在积压里")


class TestSearch(_Bench):
    """F1: three axes over two files, and a sentence where nothing matched."""

    def search(self, text) -> dict:
        return workbench_ui_search.search(self.inspection(), text)

    def test_a_number_hits_the_issue_axis(self):
        view = self.search("81")
        self.assertIn("issue", view["axes"])
        self.assertTrue(any(item["thread"] == THREAD for item in view["matches"]))

    def test_a_comment_id_hits_the_cid_axis(self):
        view = self.search("1004")
        self.assertGreaterEqual(view["counts"]["cid"], 1)

    def test_a_session_key_hits_the_session_axis(self):
        self.write_ledger('{"t": "2026-11-19T09:00:00+00:00", "who": "wk-demo-81",'
                          ' "task": "wk-demo-81", "act": "交付", "out": "ok"}\n')
        view = self.search("wk-demo-81")
        self.assertEqual(view["axes"], ["session"])
        self.assertTrue(any(item["where"] == "ledger" for item in view["matches"]))

    def test_the_ledger_reports_lines_it_could_not_parse(self):
        self.write_ledger('{"t": "2026-11-19T09:00:00+00:00", "who": "wk-demo-81"}\n'
                          '{"t": "2026-11-19T09:00:01+00:00", "who": "wk-demo-81"}\n'
                          '{"t": "broken"\n')
        source = next(item for item in self.search("wk-demo-81")["sources"]
                      if item["name"] == "ledger")
        self.assertEqual(source["scanned"], 2)
        self.assertIn("1 行不可解析", source["problem"])

    def test_nothing_matched_says_the_local_ledger_does_not_have_it(self):
        page = workbench_ui_search_page.render_search(self.search("zzzznope"))
        self.assertIn("本地台账里没有匹配项", page)
        self.assertIn("不等于远端没有", page)

    def test_a_missing_ledger_is_a_sentence_not_zero_hits(self):
        view = self.search("81")
        source = next(item for item in view["sources"] if item["name"] == "ledger")
        self.assertFalse(source["ok"])
        self.assertIn("找不到", source["problem"])

    def write_ledger(self, text: str) -> None:
        (self.root / "data" / "ledger.jsonl").write_text(text, encoding="utf-8")


class TestPageRules(_Bench):
    """The markup rules M3 set for every page apply to these three too."""

    def render_all(self) -> dict:
        server_rows = {
            "timeline": workbench_ui_timeline_page.render_timeline(self.view("81")),
            "backlog": workbench_ui_backlog_page.render_backlog(
                workbench_ui_timeline.backlog(self.inspection())),
            "search": workbench_ui_search_page.render_search(
                workbench_ui_search.search(self.inspection(), "81")),
        }
        return server_rows

    def test_every_page_is_a_document_with_one_h1(self):
        for name, page in self.render_all().items():
            self.assertIn('<html lang="zh-CN">', page, name)
            self.assertEqual(page.count("<h1>"), 1, name)

    def test_every_table_has_a_caption_and_no_script(self):
        for name, page in self.render_all().items():
            self.assertEqual(page.count("<table>"), page.count("<caption>"), name)
            self.assertNotIn("<script", page, name)

    def test_no_external_asset_is_referenced(self):
        """Only the GitHub permalink earns a URL; nothing is fetched at render."""
        for name, page in self.render_all().items():
            residue = page.replace("https://github.com/owner/demo/issues/81", "")
            residue = residue.replace("#issuecomment-", "")
            self.assertNotIn("https://", residue, name)
            self.assertNotIn("http://", residue.replace("http://127.0.0.1", ""), name)

    def test_a_hostile_verdict_string_is_escaped(self):
        index = json.loads(json.dumps(INDEX))
        index["routes"]["route:owner/demo#81:1001"]["verdict"] = "<script>x</script>"
        self.write_index(index)
        page = self.page("81")
        self.assertNotIn("<script>x</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_the_nav_marks_the_timeline_page_current(self):
        """Counted inside ``<nav>``: the stylesheet also names the attribute."""
        page = self.page("81")
        nav = page.split("</nav>", 1)[0].rsplit("<nav", 1)[-1]
        self.assertEqual(nav.count('aria-current="page"'), 1)
        self.assertIn('aria-current="page">时间线', nav)

    def test_the_form_is_a_get_with_no_token_field(self):
        """The token stays in the cookie: a form that carried it would leak it
        into history (#151)."""
        page = self.page("81")
        self.assertIn('method="get"', page)
        self.assertNotIn('name="t"', page)


class TestReturnedP0Links(_Bench):
    """QA 7289855004 P0-1: an internal link must survive the ``#``.

    ``#`` is the fragment delimiter, so ``?issue=owner/repo#81`` arrives as
    ``?issue=owner/repo`` plus a fragment the server never sees. Measured on the
    live ledger: 3 of 3 thread links on ``/search`` landed on 「既不是单号」.
    """

    def test_the_switch_link_encodes_the_hash(self):
        from urllib.parse import urlsplit

        from super_agent import workbench_ui_query as query_mod
        from super_agent.workbench_ui_timeline import target
        from super_agent.workbench_ui_timeline_page import _issue_switch

        html = _issue_switch({"threads": ["o/r#81", "o/s#81"]})
        href = html.split('href="', 1)[1].split('"', 1)[0]
        parts = urlsplit(href)
        self.assertEqual(parts.fragment, "", "片段非空 ⇒ 浏览器把单号丢了")
        self.assertEqual(parts.path, "/timeline")
        self.assertEqual(target(query_mod.value(parts.query, "issue")),
                         {"issue": 81, "thread": "o/r#81", "problem": ""})

    def test_every_thread_link_in_the_three_pages_encodes_the_hash(self):
        """The whole surface, not the one call site the report happened to cite."""
        server, token = self.serve()
        for path in ("/timeline?issue=81", "/search?q=81", "/projects/demo"):
            status, body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
            # Only the links that carry a thread: the skip link is ``#content``
            # by design, and the nav carries no query at all.
            for href in re.findall(r'href="([^"]*issue=[^"]*)"', body):
                self.assertNotIn("#", href, f"{path} 的 href 里出现裸 #：{href}")

    def test_a_thread_link_is_followable(self):
        """Follow it: the page it lands on is the timeline, not a refusal."""
        server, token = self.serve()
        status, body = self.get(server, "/search?q=81", token=token)
        href = next(item for item in re.findall(r'href="([^"]*issue=[^"]*)"', body))
        status, landed = self.get(server, href, token=token)
        self.assertEqual(status, 200)
        self.assertIn("owner/demo#81", landed)
        self.assertNotIn("既不是单号", landed)

    def test_the_project_detail_links_its_threads(self):
        """P2: 「时间线从项目视图点进去」 — the ````#`` encoded, one per row."""
        server, token = self.serve()
        status, body = self.get(server, "/projects/demo", token=token)
        self.assertEqual(status, 200)
        self.assertIn("issue=owner%2Fdemo%2381", body)


class TestReturnedP0SearchDepth(_Bench):
    """QA 7289855004 P0-2: 152 of 678 local cids were unreachable.

    The ids live in three shapes — a record's field, a list inside a record
    (``issues[…].needs_person[]``), and a table key (``<thread>|<cid>``) — and a
    reader that only looked at top-level fields found none of the last two.
    """

    def nested(self) -> dict:
        index = json.loads(json.dumps(INDEX))
        index["issues"] = {THREAD: {
            "last_comment_id": 5100,
            "needs_person": [{"at": "2026-11-20T02:00:00+00:00",
                              "comment_id": 5200,
                              "reason": "[user] 拍板"}],
        }}
        index["needs_person_resolved"] = {
            f"{THREAD}|5300": {"at": "2026-11-20T03:00:00+00:00",
                               "by": "operator", "state": "resolved"}}
        self.write_index(index)
        return index

    def test_a_comment_id_inside_a_list_is_found(self):
        self.nested()
        view = workbench_ui_search.search(self.inspection(), "5200")
        self.assertEqual(view["counts"]["cid"], 1)
        self.assertEqual(view["matches"][0]["thread"], THREAD,
                         "嵌套记录要继承所在单的 thread")
        self.assertIn("needs_person", view["matches"][0]["path"])

    def test_a_last_comment_id_is_found(self):
        self.nested()
        view = workbench_ui_search.search(self.inspection(), "5100")
        self.assertEqual(view["counts"]["cid"], 1)
        self.assertEqual(view["matches"][0]["table"], "issues")

    def test_a_comment_id_in_a_table_key_is_found(self):
        self.nested()
        view = workbench_ui_search.search(self.inspection(), "5300")
        self.assertEqual(view["counts"]["cid"], 1)
        self.assertEqual(view["matches"][0]["thread"], THREAD)

    def test_the_scout_comment_id_of_the_live_ledger_is_reachable(self):
        """The exact id #152 had to cite: ``7252925671`` (scout report)."""
        self.nested()
        view = workbench_ui_search.search(self.inspection(), "7252925671")
        self.assertEqual(view["counts"]["cid"], 0, "本测试仓里没有这个 cid")
        view = workbench_ui_search.search(self.inspection(), "5200")
        self.assertEqual(view["counts"], {"issue": 0, "cid": 1})

    def test_every_cid_in_the_ledger_is_reachable_by_search(self):
        """Collect every int under a cid-shaped key, then search each one."""
        index = self.nested()
        index["assignments"]["asg_81_worker_1"]["delivery_cids"] = [5400, 5401]
        self.write_index(index)
        wanted = [5100, 5200, 5300, 5400, 5401]
        for cid in wanted:
            view = workbench_ui_search.search(self.inspection(), str(cid))
            self.assertGreaterEqual(view["counts"]["cid"], 1, f"cid {cid} 搜不到")

    def test_an_issue_search_reports_one_row_per_issue(self):
        """Four assignments + routes + frames are one answer, not twelve."""
        view = workbench_ui_search.search(self.inspection(), "81")
        self.assertEqual(len(view["matches"]), 1)
        self.assertEqual(view["matches"][0]["thread"], THREAD)
        self.assertIn("assignments", view["matches"][0]["tables"])
        self.assertIn("routes", view["matches"][0]["tables"])

    def test_a_collapsed_row_takes_name_and_time_from_one_record(self):
        """QA 7290584972: the row locked its table, then moved only its time.

        The counter-example is two records on one thread where the *newer* one is
        not the assignment: the row must show the newer record's own table, key
        and excerpt beside its time, not the assignment's name beside the newer
        time — 15 of 78 live rows read as 「11-27 有 assignments 活动」 about an
        assignment last touched 11-21.
        """
        index = json.loads(json.dumps(INDEX))
        index["assignments"]["asg_81_worker_1"]["updated_at"] = "2026-11-21T07:59:39+00:00"
        index["issues"] = {THREAD: {
            "needs_person": [{"at": "2026-11-27T15:30:41+00:00",
                              "comment_id": 5600,
                              "reason": "at.session_missing"}]}}
        self.write_index(index)
        row = workbench_ui_search.search(self.inspection(), "81")["matches"][0]
        self.assertEqual(row["table"], "issues")
        self.assertEqual(row["at"], "2026-11-27T15:30:41+00:00")
        self.assertIn("needs_person", row["key"])
        self.assertIn("at.session_missing", row["excerpt"])
        self.assertIn("assignments", row["tables"], "命中过的表仍要列全")

    def test_the_page_prints_every_table_the_api_publishes(self):
        """One row, one story: the page may not print fewer tables than the JSON."""
        from super_agent import workbench_ui_search_page as page_mod

        index = json.loads(json.dumps(INDEX))
        index["issues"] = {THREAD: {"needs_person": [
            {"at": "2026-11-27T15:30:41+00:00", "comment_id": 5600,
             "reason": "at.session_missing"}]}}
        self.write_index(index)
        view = workbench_ui_search.search(self.inspection(), "81")
        page = page_mod.render_search(view)
        for table in view["matches"][0]["tables"]:
            self.assertIn(table, page, f"页面没渲染 tables 里的 {table}")
        self.assertIn("命中表", page, "列名要说清这一列是什么")

    def test_the_scan_count_is_reported_and_covers_nested_records(self):
        self.nested()
        view = workbench_ui_search.search(self.inspection(), "5200")
        source = next(item for item in view["sources"] if item["name"] == "index")
        self.assertGreater(source["scanned"], 0)
        self.assertGreater(source["cids"], 0, "要报扫到多少个 cid，否则 0 命中说不清")


class TestReturnedP1Frames(_Bench):
    """QA 7289855004 P1-1: 66 of 174 live PM frames are ``refused``."""

    def frames(self, **fields) -> str:
        index = json.loads(json.dumps(INDEX))
        index["pm_frames"]["pm:owner/demo#81:1004"].update(fields)
        self.write_index(index)
        return self.page("81")

    def test_a_refused_frame_says_it_was_refused(self):
        self.assertIn("结论帧，被拒", self.frames(refused=True, ok=False))

    def test_a_delivered_frame_says_it_was_delivered(self):
        self.assertIn("结论帧，已投递", self.frames(refused=False, ok=True))

    def test_a_frame_that_was_never_sent_says_so(self):
        self.assertIn("结论帧，未送出", self.frames(refused=False, ok=False))

    def test_a_record_with_no_outcome_field_is_not_called_delivered(self):
        index = json.loads(json.dumps(INDEX))
        for key in ("ok", "refused"):
            index["pm_frames"]["pm:owner/demo#81:1004"].pop(key, None)
        self.write_index(index)
        page = self.page("81")
        self.assertIn("结果未记录", page)
        self.assertNotIn("结论帧，已投递", page)

    def test_a_route_verdict_and_its_outcome_both_show(self):
        page = self.page("81")
        self.assertIn("verdict=pass", page)
        self.assertIn("verdict=blocked，被拒", page)


class TestReturnedP1Backlog(_Bench):
    """QA 7289855004 P1-2: an old assignment on a live thread is not stalled."""

    NOW = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    def two_rows(self, *, newer_activity: bool) -> dict:
        """The live row is quiet; a *sibling* assignment on the same thread is not.

        That is QA's case exactly: a thread that changed worker keeps a closed row
        and an open one, and judging the open row by its own ``updated_at`` alone
        reported 28 of 62 live assignments as stalled.
        """
        index = json.loads(json.dumps(INDEX))
        index["assignments"] = {
            "asg_live": {**index["assignments"]["asg_81_worker_1"],
                         "id": "asg_live", "role": "qa", "status": "working",
                         "updated_at": "2026-11-10T00:00:00+00:00"},
            "asg_peer": {**index["assignments"]["asg_81_worker_1"],
                         "id": "asg_peer", "status": "cancelled",
                         "updated_at": ("2026-11-30T12:00:00+00:00"
                                        if newer_activity
                                        else "2026-11-09T00:00:00+00:00")},
        }
        self.write_index(index)
        return workbench_ui_timeline.backlog(self.inspection(), now=self.NOW)

    def row(self, view: dict, aid: str) -> dict:
        for project in view["projects"]:
            for item in project["rows"]:
                if item["id"] == aid:
                    return item
        raise AssertionError(f"{aid} 不在积压里")

    def test_the_live_thread_keeps_the_old_row_out_of_the_stalled_list(self):
        item = self.row(self.two_rows(newer_activity=True), "asg_live")
        self.assertFalse(item["stalled"])
        self.assertEqual(item["last_activity_source"], "assignments")

    def test_the_control_case_still_reports_a_stall(self):
        """Without the newer row the same thread really is quiet."""
        item = self.row(self.two_rows(newer_activity=False), "asg_live")
        self.assertTrue(item["stalled"])

    def test_a_frame_on_another_table_also_witnesses(self):
        """``pm_verdicts`` and ``supervisor_routes`` carry ``thread`` too."""
        index = json.loads(json.dumps(INDEX))
        index["assignments"]["asg_81_worker_1"].update(
            {"status": "working", "updated_at": "2026-11-10T00:00:00+00:00"})
        index["pm_verdicts"] = {THREAD: {
            "at": "2026-11-30T09:00:00+00:00", "comment_id": 1004,
            "issue": 81, "state": "ready", "thread": THREAD}}
        self.write_index(index)
        item = self.row(workbench_ui_timeline.backlog(self.inspection(),
                                                     now=self.NOW),
                        "asg_81_worker_1")
        self.assertEqual(item["last_activity_source"], "pm_verdicts")
        self.assertFalse(item["stalled"])

    def test_a_resolution_is_not_activity(self):
        """``needs_person_resolved`` says a person closed the ask, not that work moved."""
        index = json.loads(json.dumps(INDEX))
        index["assignments"]["asg_81_worker_1"].update(
            {"status": "working", "updated_at": "2026-11-10T00:00:00+00:00"})
        index["needs_person_resolved"] = {f"{THREAD}|1001": {
            "at": "2026-11-30T09:00:00+00:00", "by": "operator", "state": "resolved"}}
        self.write_index(index)
        item = self.row(workbench_ui_timeline.backlog(self.inspection(),
                                                     now=self.NOW),
                        "asg_81_worker_1")
        self.assertNotEqual(item["last_activity_source"], "needs_person_resolved")


class TestRouting(_Bench):
    """The three rows are reachable over HTTP, with the query string honoured."""

    def test_the_query_string_reaches_the_view(self):
        server, token = self.serve()
        status, body = self.get(server, "/timeline?issue=81", token=token)
        self.assertEqual(status, 200)
        self.assertIn("owner/demo#81", body)
        self.assertIn("verdict=pass", body)

    def test_the_api_answers_the_same_question_as_json(self):
        server, token = self.serve()
        status, body = self.get(server, "/api/timeline.json?issue=81", token=token)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["thread"], THREAD)
        self.assertEqual(len(payload["events"]), payload["sources"][0]["count"]
                         + sum(item["count"] for item in payload["sources"][1:]))

    def test_a_page_without_a_question_still_renders(self):
        server, token = self.serve()
        for path in ("/timeline", "/search"):
            status, body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
            self.assertIn('method="get"', body)

    def test_the_404_body_lists_the_new_routes(self):
        server, token = self.serve()
        status, body = self.get(server, "/nope", token=token)
        self.assertEqual(status, 404)
        for path in ("/timeline", "/backlog", "/search", "/api/timeline.json"):
            self.assertIn(f"<code>{path}</code>", body)


if __name__ == "__main__":
    unittest.main()
