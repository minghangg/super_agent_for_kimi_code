"""#149: the home page — three buckets, the user's decisions, the delivery strip.

Every case runs the **production path**: ``workbench_ui_home.home`` reads a real
scratch workbench through ``workbench_ui_view.inspect``, ``reporter.collect``
builds the report, and the page cases go through a real socket so the route
table, the token and the "GET writes nothing" measurement are the real ones.

Mapping (#149 硬判据 → case):

1. read-only, GET writes nothing .... ``TestReadOnly`` (whole-tree ``(mtime_ns,
   size)`` before and after every page and every JSON route)
2. unknown data is not zero ......... ``TestUnknown`` (``source_error``／broken
   ``index.json`` ⇒ red box, every bucket count ``—``)
3. ``index_ok=False`` is visible .... ``TestUnknown.index_unreadable_is_red``
4. no second reader ................ ``TestDelegation`` (``reporter.collect`` is
   the only source of items; a stub proves it is called)
5. M3 token + loopback guard ....... reuse, not re-tested here (``test_workbench_ui``
   already pins it; ``TestRoutes`` only proves the new routes are behind it)

Bucket mapping is pinned literally in ``TestBuckets``: the ticket says
``decision`` but the reporter's categories are ``user``/``role``/``blocked``, and
a test that asserted ``f(x) == f(x)`` would not catch the two drifting apart.
"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import page_modules, third_party_imports

from super_agent import (
    agent_config,
    reporter,
    workbench_ui_delivery,
    workbench_ui_home,
    workbench_ui_home_page,
    workbench_ui_serve,
    workbench_ui_view,
)

ROOT = Path(__file__).resolve().parent.parent

THREAD = "owner/demo#7"
AGENT_DOC = {
    "schema_version": 1,
    "role": "supervisor",
    "mode": "observe",
    "paths": {"state_dir": "data"},
    "github": {"source": "none"},
}
ALLOWLIST = {"schema_version": 1, "projects": {}}


def _index(*, needs=None, assignments=None) -> dict:
    return {"version": 1, "meta": {},
            "issues": {THREAD: {"state": "needs_person",
                                "needs_person": list(needs or [])}},
            "assignments": dict(assignments or {})}


class _Home(unittest.TestCase):
    """A scratch workbench; nothing here touches the real one."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash", "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(json.dumps(ALLOWLIST), encoding="utf-8")
        self._saved = {key: os.environ.get(key) for key in (
            agent_config.ENV_FILE, "SAFKC_WORKBENCH")}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    # ------------------------------------------------------------- fixtures
    def index(self, **kw) -> None:
        (self.root / "data" / "index.json").write_text(
            json.dumps(_index(**kw)), encoding="utf-8")

    def delivery(self, **state) -> None:
        payload = {"v": 1, "baseline_established": True,
                   "pending": {}, "stats": {"date": "2026-11-29"}}
        payload.update(state)
        (self.root / "data" / workbench_ui_delivery.STATE_NAME).write_text(
            json.dumps(payload), encoding="utf-8")

    def view(self) -> dict:
        return workbench_ui_home.home(workbench_ui_view.inspect(self.root))

    def page(self) -> str:
        return workbench_ui_home_page.render_home(self.view())

    def tree(self) -> dict:
        return {path.relative_to(self.root).as_posix():
                (path.stat().st_mtime_ns, path.stat().st_size)
                for path in sorted(self.root.rglob("*"))}

    def serve(self, *, token: str = "tok-1234567890"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=lambda: workbench_ui_view.inspect(self.root))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, token: str) -> tuple[int, str]:
        url = f"http://127.0.0.1:{server.server_address[1]}{path}?t={token}"
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status, response.read().decode("utf-8")


class TestBuckets(_Home):
    """B1: three buckets, each fed by the reporter's own category."""

    def test_the_three_categories_are_the_reporters_not_the_tickets(self):
        """The ticket says ``decision``; the reporter says ``role``.

        Pinned as literals on both sides: ``reporter.CATEGORIES`` is the source,
        and ``BUCKETS`` must cover it exactly. A test written as
        ``BUCKETS == BUCKETS`` would pass while a rename broke the page.
        """
        self.assertEqual(reporter.CATEGORIES, ("user", "role", "blocked"))
        mapped = {category for _key, category, _title in workbench_ui_home.BUCKETS}
        self.assertEqual(mapped, set(reporter.CATEGORIES))

    def test_each_row_lands_in_exactly_one_bucket(self):
        self.index(needs=[
            {"comment_id": 11, "reason": "[user] 请用户拍板发布窗口",
             "at": "2026-11-29T02:00:00Z"},
            {"comment_id": 12, "reason": "[decision] 需要 supervisor 裁决",
             "at": "2026-11-29T03:00:00Z"},
        ], assignments={"a1": {"id": "a1", "thread": "owner/demo#9", "issue": 9,
                              "status": "blocked",
                              "tombstone": {"reason": "投递失败"}}})
        view = self.view()
        self.assertEqual(view["status"], "action")
        self.assertEqual([bucket["count"] for bucket in view["buckets"]], [1, 1, 1])
        self.assertEqual(view["total"], 3)
        self.assertEqual(view["unlisted_categories"], [])
        keys = {bucket["key"]: [row["number"] for row in bucket["rows"]]
                for bucket in view["buckets"]}
        self.assertEqual(keys, {"wait": [7], "decide": [7], "busy": [9]})

    def test_b2_lists_the_users_decisions_separately_and_links_them(self):
        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        view = self.view()
        self.assertEqual(len(view["pending_decisions"]), 1)
        row = view["pending_decisions"][0]
        self.assertEqual(row["url"], "https://github.com/owner/demo/issues/7")
        self.assertIn('href="https://github.com/owner/demo/issues/7"', self.page())

    def test_a_bare_numeric_key_gets_no_link(self):
        """A legacy key has no repository, so a URL would point at somebody else."""
        self.assertEqual(workbench_ui_home.issue_url({"key": "7"}), "")
        self.assertEqual(workbench_ui_home.issue_url({"key": "owner/demo#7"}),
                         "https://github.com/owner/demo/issues/7")


class TestUnknown(_Home):
    """Criteria 2 and 3: unreadable is red and numberless, never zero."""

    def test_index_unreadable_is_red_and_shows_no_count(self):
        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        (self.root / "data" / "index.json").rename(self.root / "data" / "index.bak")
        view = self.view()
        self.assertEqual(view["status"], "unknown")
        self.assertFalse(view["index_ok"])
        self.assertIsNone(view["total"])
        self.assertIsNone(view["counts"]["user"])
        for bucket in view["buckets"]:
            self.assertIsNone(bucket["count"], bucket["key"])
        page = self.page()
        self.assertIn('class="error"', page)
        self.assertIn('role="alert"', page)
        for key in ("wait", "decide", "busy"):
            self.assertIn(f'id="bucket-{key}"', page)
        self.assertNotIn("0 项", page)
        self.assertIn("计数不可信", page)

    def test_a_missing_index_is_unknown_too(self):
        """A fresh root has no index: that is "cannot read", not "nothing to do"."""
        view = self.view()
        self.assertEqual(view["status"], "unknown")
        self.assertIsNone(view["total"])

    def test_the_second_screen_hides_counts_it_cannot_compute(self):
        """``0`` from an unreadable index is the same lie as ``0`` in a bucket."""
        self.index()
        (self.root / "data" / "index.json").rename(self.root / "data" / "index.bak")
        page = self.page()
        self.assertIn("非终态 assignment", page)
        self.assertNotIn("<dt>非终态 assignment</dt><dd>0</dd>", page)

    def test_a_missing_log_is_not_a_zero_line_count(self):
        """``events.jsonl`` absent: ``0`` lines would read as "a quiet engine"."""
        self.index()
        page = self.page()
        self.assertIn("<dt>events 行数</dt><dd>无文件</dd>", page)


class TestDelivery(_Home):
    """B4: the delivery strip, with the three shapes the ticket warns about."""

    def test_pending_is_a_dict_and_shown_by_length(self):
        self.index()
        self.delivery(pending={"dl-1": {"repo": "owner/demo", "issue": 7,
                                        "project": "demo", "evidence": "完工",
                                        "nudge_ts": 1764000000.0,
                                        "escalated": False}},
                      stats={"date": "2026-11-29", "undelivered": 3,
                             "nudges": 5, "escalations": 1})
        view = self.view()["delivery"]
        self.assertEqual(view["pending"], 1)
        self.assertEqual(view["undelivered_today"], 3)
        self.assertEqual(view["stats_date"], "2026-11-29")
        page = self.page()
        self.assertIn("今天的未投递计数（当日累计）", page,
                      "当日累计与「当前等待」必须分开标注")

    def test_a_missing_state_file_says_no_record_not_zero(self):
        self.index()
        view = self.view()["delivery"]
        self.assertFalse(view["found"])
        self.assertIsNone(view["pending"])
        self.assertTrue(view["reasons"])
        page = self.page()
        self.assertIn("无记录", page)
        self.assertNotIn("pending（已发出的提醒等 PM 收据）</dt><dd>0", page)

    def test_a_missing_undelivered_log_is_no_record(self):
        self.index()
        self.delivery()
        log = self.view()["delivery"]["log"]
        self.assertFalse(log["exists"])
        self.assertIn("不是「0 条失败」", self.page())

    def test_pending_at_the_queue_ceiling_is_red(self):
        """``DELIVERY_PENDING_MAX`` is the queue's own unit (QA 7257200648 P1)."""
        self.index()
        cap = workbench_ui_delivery.thresholds()
        pending = {f"dl-{i}": {"repo": "owner/demo", "issue": i,
                               "nudge_ts": 1764000000.0} for i in range(cap)}
        self.delivery(pending=pending)
        view = self.view()["delivery"]
        self.assertEqual(view["pending_red_at"], cap)
        self.assertTrue(view["pending_red"])
        page = self.page()
        self.assertIn('role="alert"', page)
        self.assertIn("pending 已达", page)
        self.assertIn("队列裁剪上限", page)

    def test_a_healthy_queue_is_not_red(self):
        """The live deployment's shape: 31 pending, nothing else wrong.

        Measured on 2026-11-29: ``pending=31``, ``undelivered=0``,
        ``escalations=0``, ``breakers={}``. The first delivery compared 31
        against ``DELIVERY_MAX_PER_DAY`` (20) — one thread's daily budget — and
        painted this healthy queue red on every visit, which is the failure the
        QA rejection recorded. 31 is also the number this test pins, so the
        regression cannot come back through a threshold that happens to be
        smaller than the live queue.
        """
        self.index()
        live = 31
        self.assertLess(live, workbench_ui_delivery.thresholds(),
                        "现网条数必须低于判红阈值，否则页面恒红")
        pending = {f"dl-{i}": {"repo": "owner/demo", "issue": i,
                              "nudge_ts": 1764000000.0, "escalated": True}
                   for i in range(live)}
        self.delivery(pending=pending, stats={"date": "2026-11-29",
                                             "undelivered": 0,
                                             "escalations": 0, "nudges": 20})
        view = self.view()["delivery"]
        self.assertEqual(view["pending"], live)
        self.assertFalse(view["pending_red"])
        page = self.page()
        self.assertNotIn("队列裁剪上限", page)

    def test_the_threshold_is_the_queues_own_and_not_the_per_thread_budget(self):
        """The unit, pinned: a per-thread daily budget cannot grade a global queue."""
        from super_agent import decide_watch

        self.assertEqual(workbench_ui_delivery.thresholds(),
                         decide_watch.DELIVERY_PENDING_MAX)
        self.assertNotEqual(workbench_ui_delivery.thresholds(),
                            decide_watch.DELIVERY_MAX_PER_DAY,
                            "判红阈值不得取单张单的当日投递上限")

    def test_a_wrong_shaped_pending_is_refused_not_rendered_as_zero(self):
        self.index()
        self.delivery(pending=[])
        view = self.view()["delivery"]
        self.assertFalse(view["ok"])
        self.assertIn("pending 不是对象", view["problem"])
        self.assertIn("投递告警不可信", self.page())


class TestDelegation(_Home):
    """Criterion 4: the items come from ``reporter.collect`` and nothing else."""

    def test_the_reporter_is_the_only_reader_of_the_index(self):
        from unittest import mock

        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        real = reporter.collect
        calls = []

        def spy(engine, **kw):
            calls.append(kw)
            return real(engine, **kw)

        with mock.patch.object(reporter, "collect", side_effect=spy):
            view = self.view()
        self.assertEqual(len(calls), 1)
        self.assertEqual(view["total"], 1)

    def test_no_source_is_used_so_no_network_is_touched(self):
        """``source=None``: the reporter itself says why each quote is missing."""
        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        row = self.view()["buckets"][0]["rows"][0]
        self.assertEqual(row["quote"], "")
        self.assertTrue(row["quote_error"])

    def test_the_reporter_is_never_asked_for_a_quote(self):
        from unittest import mock

        self.index()
        from super_agent import github_source

        def refuse(*_a, **_kw):
            raise AssertionError("首页不该构造任何数据源")

        with mock.patch.object(github_source, "build", side_effect=refuse):
            self.assertIsNotNone(self.view())


class TestReadOnly(_Home):
    """Criterion 1: a GET writes nothing, measured on the whole tree."""

    def test_get_on_every_route_leaves_the_tree_identical(self):
        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        self.delivery(pending={"dl-1": {"repo": "owner/demo", "issue": 7,
                                        "nudge_ts": 1764000000.0}})
        server, token = self.serve()
        before = self.tree()
        for path in ("/", "/deployment", "/projects", "/config", "/backups",
                     "/api/home.json", "/api/inspect.json", "/api/overview.json",
                     "/api/config.json", "/api/backups.json", "/api/projects.json"):
            status, _body = self.get(server, path, token)
            self.assertEqual(status, 200, path)
        self.assertEqual(before, self.tree(),
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(self.tree()) ^ set(before))))

    def test_a_missing_runtime_dir_is_not_created(self):
        """``Store(root)`` would ``mkdir``; a GET must refuse instead."""
        import shutil

        shutil.rmtree(self.root / "data")
        view = self.view()
        self.assertFalse(view["buckets_known"])
        self.assertIn("运行态目录不存在", view["unknown_reasons"][0])
        self.assertFalse((self.root / "data").exists(), "GET 创造了运行态目录")

    def test_the_allowlist_last_good_copy_is_never_written(self):
        """``allowlist.load`` refreshes ``.last-good``; the home page must not."""
        self.index()
        last_good = self.root / "allowlist.json.last-good"
        self.assertFalse(last_good.exists())
        self.view()
        self.assertFalse(last_good.exists())


class TestRoutes(_Home):
    """The new routes sit behind the M3 token, and the old pages still answer."""

    def test_the_home_page_answers_and_names_the_question(self):
        self.index()
        server, token = self.serve()
        status, body = self.get(server, "/", token)
        self.assertEqual(status, 200)
        self.assertIn("现在什么需要我", body)
        self.assertEqual(body.count("<h1>"), 1)

    def test_the_home_json_carries_the_buckets(self):
        self.index()
        server, token = self.serve()
        status, body = self.get(server, "/api/home.json", token)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual([b["key"] for b in payload["buckets"]],
                         ["wait", "decide", "busy"])
        self.assertIn("delivery", payload)

    def test_the_home_page_needs_the_token_like_every_other_route(self):
        server, _token = self.serve()
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        try:
            urllib.request.urlopen(url, timeout=10)
            self.fail("没有令牌不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 401)

    def test_the_deployment_view_moved_to_its_own_route(self):
        """The old overview is still reachable — it answers a different question."""
        self.index()
        server, token = self.serve()
        status, body = self.get(server, "/deployment", token)
        self.assertEqual(status, 200)
        self.assertIn("工作台根", body)

    def test_every_page_is_a_document_with_one_h1_and_captioned_tables(self):
        self.index(needs=[{"comment_id": 11, "reason": "[user] 拍板",
                           "at": "2026-11-29T02:00:00Z"}])
        page = self.page()
        self.assertIn('<html lang="zh-CN">', page)
        self.assertEqual(page.count("<h1>"), 1)
        self.assertEqual(page.count("<table>"), page.count("<caption>"))
        self.assertNotIn("<script", page)
        self.assertNotIn("https://", page.replace(
            "https://github.com/owner/demo/issues/7", ""))


class TestDependencies(unittest.TestCase):
    """No new dependency, and the page is still not started by autostart."""

    TEMPTING = frozenset({"aiohttp", "requests", "flask", "fastapi", "jinja2",
                          "django", "starlette", "tornado", "bottle"})

    def test_the_new_modules_import_no_third_party_package(self):
        """Same one implementation as ``test_workbench_ui``; see its docstring.

        The module list is gone on purpose: the two copies had drifted (3 vs 7
        modules) while sharing a name, so neither was the rule it claimed.
        """
        candidates = page_modules(ROOT)
        if not candidates:
            self.fail(f"{ROOT / 'super_agent'} 下没有 workbench_ui*.py：断言会空转通过")
        for path in candidates:
            hits = third_party_imports(path, self.TEMPTING)
            self.assertEqual(hits, [], f"{path.name}: {hits}")

    def test_nothing_starts_the_page(self):
        """#156 (2026-11-29) replaced the M3 ruling this case encoded.

        The old rule was "the page starts by hand, never resident", and it was
        written down **twice** — here and in ``test_workbench_ui.py``. #156
        changed one copy and this one kept asserting the old behaviour, which is
        how a green PR left the full suite red. The surviving half is the part
        both copies agreed on and nobody overturned: ``autostart`` stays out of
        it, because a scheduled task would be a second owner of one port.

        The launcher half now lives in exactly one place —
        ``test_workbench_ui.TestDependencies.test_the_page_is_started_by_the_launcher_and_not_by_autostart``
        — so the next change to this rule has one place to land.
        """
        autostart = (ROOT / "super_agent" / "autostart.py").read_text(encoding="utf-8")
        self.assertNotIn("workbench_ui", autostart,
                         "autostart 不该启动这个页面：端口只许一个主人")


if __name__ == "__main__":
    unittest.main()
