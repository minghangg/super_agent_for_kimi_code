"""#153 F2/F3: ``/events`` and ``/audit``, and the tail reader under both.

What these cases hold, and why each one exists
---------------------------------------------
The dispatch's four 硬判据, in its own order:

1. **只读** — a GET writes nothing, checked as a whole-tree ``(mtime_ns, size)``
   snapshot (``page_support.tree``). A per-file assertion would miss the file a
   page forgot it wrote.
2. **不整读大文件** — the reader must stay inside its byte budget. The
   measurement is ``read_bytes`` on a file several times the cap, plus a case
   proving the answer did not come from the whole file.
3. **缺失不显示成空** — an absent ``events.jsonl``/``ledger.jsonl`` prints
   「未找到」 with a reason, and no table.
4. **复用 M3 token 与 loopback guard** — the new pages answer 401 without the
   token and 421 for a foreign ``Host``, through the same handler.

Two more cases come from faults this ticket's own reading found:

* the live ledger carries **two row shapes** (``who/task/out`` and
  ``role/repo/issue/note``); a page that knew only the first would print an empty
  ``who`` column for every recent row, which reads as "nothing was recorded";
* an unknown ``?type=`` value must be **refused by name**, not answered with an
  empty table — "that filter is not a thing" and "no events of that type" are two
  different facts.

Run: ``python -m pytest tests/test_iss153_audit.py -q``
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import page_support
from health_support import AGENT_DOC, ALLOWLIST
from page_support import assert_m3_guards

from super_agent import (
    agent_config,
    workbench_ui,
    workbench_ui_audit,
    workbench_ui_audit_page,
    workbench_ui_cell,
    workbench_ui_events,
    workbench_ui_events_page,
    workbench_ui_health,
    workbench_ui_serve,
    workbench_ui_states,
    workbench_ui_view,
)
from super_agent import (
    workbench_jsonl_tail as tail_mod,
)


class Bench(unittest.TestCase):
    """A scratch workbench with both logs; nothing here touches the real one."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(json.dumps(ALLOWLIST),
                                                  encoding="utf-8")
        self._saved = {key: os.environ.get(key)
                       for key in (agent_config.ENV_FILE, "SAFKC_WORKBENCH")}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()
        workbench_ui_health._HEAD_CACHE.clear()

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        workbench_ui_health._HEAD_CACHE.clear()
        self._tmp.cleanup()

    # ------------------------------------------------------------- fixtures
    def events(self, rows: list[dict], *, name: str = "events.jsonl") -> Path:
        path = self.root / "data" / name
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                for row in rows), encoding="utf-8")
        return path

    def ledger(self, rows: list[dict], *, name: str = "ledger.jsonl") -> Path:
        path = self.root / "data" / name
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                for row in rows), encoding="utf-8")
        return path

    def view(self, *args) -> dict:
        return workbench_ui_events.events(workbench_ui_view.inspect(self.root),
                                          *args)

    def audit_view(self) -> dict:
        return workbench_ui_audit.audit(workbench_ui_view.inspect(self.root))

    def serve(self, *, token: str = "tok-153"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=lambda: workbench_ui_view.inspect(self.root))
        server_thread_stop = server.shutdown
        self.addCleanup(server.server_close)
        self.addCleanup(server_thread_stop)
        import threading
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, chosen

    def get(self, server, path: str, token: str,
            headers: dict | None = None) -> tuple[int, str]:
        import urllib.error
        import urllib.request
        sep = "&" if "?" in path else "?"
        url = f"http://127.0.0.1:{server.server_address[1]}{path}{sep}t={token}"
        request = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


EVENT_ROWS = [
    {"at": "2026-12-01T01:00:00+00:00", "type": "run.started", "round_seq": 1},
    {"at": "2026-12-01T01:01:00+00:00", "type": "route.decided", "verdict": "dispatch",
     "thread": "owner/repo#1"},
    {"at": "2026-12-01T01:02:00+00:00", "type": "assignment.delivery",
     "assignment": "asg_1", "comment_id": 11},
    {"at": "2026-12-01T01:03:00+00:00", "type": "session.bound", "key": "wk-1",
     "sid": "session_abc"},
    {"at": "2026-12-01T01:04:00+00:00", "type": "launcher.started", "mode": "assist"},
]

LEGACY_ROW = {"t": "2026-11-01T10:00:00+08:00", "who": "steward", "task": "t-1",
              "act": "删了三份备份", "out": "盘 51%->50%", "ok": True, "tok": 0}
ENGINE_ROW = {"t": "2026-12-01T04:33:15+08:00", "role": "pm", "act": "comment",
              "repo": "owner/repo", "issue": 153, "ok": True,
              "note": "cid:72;title:[pm]-[派单]"}


class TestEvents(Bench):
    """F2: the stream page, its four filters and its refusals."""

    events = Bench.events
    ledger = Bench.ledger
    view = Bench.view
    serve = Bench.serve
    get = Bench.get

    def test_the_newest_events_are_shown_with_their_type_and_fields(self):
        self.events(EVENT_ROWS)
        view = self.view()
        self.assertTrue(view["ok"])
        self.assertTrue(view["found"])
        self.assertEqual(view["count"], 5)
        self.assertEqual(view["matched"], 5)
        self.assertEqual(view["truncated"], 0)
        self.assertEqual(view["rows"][0]["type"], "launcher.started",
                         "最新的一条应排在最前")
        self.assertEqual(view["rows"][3]["type"], "route.decided")
        self.assertIn("thread=owner/repo#1", view["rows"][3]["detail"])

    def test_the_four_published_filters_select_one_family_each(self):
        self.events(EVENT_ROWS)
        expected = {"route": ["route.decided"],
                    "assignment": ["assignment.delivery"],
                    "session": ["session.bound"],
                    "launcher": ["launcher.started"]}
        for name, types in expected.items():
            view = self.view(name)
            self.assertEqual([row["type"] for row in view["rows"]], types,
                             f"{name} 过滤结果不对")

    def test_an_unknown_filter_is_refused_by_name_not_answered_empty(self):
        """判据: 边界「不提供任意 grep」— a typo must not look like 'no events'."""
        self.events(EVENT_ROWS)
        view = self.view("route.*")
        self.assertEqual(view["code"], "filter_unknown")
        self.assertIn("route", view["problem"])
        self.assertEqual(view["rows"], [])
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("不是本页支持的过滤项", page)
        self.assertNotIn("<table>", page)

    def test_a_missing_stream_says_not_found_and_shows_no_table(self):
        """判据 3: 数据缺失不显示成空."""
        view = self.view()
        self.assertEqual(view["code"], "events_missing")
        self.assertFalse(view["found"])
        self.assertEqual(view["count"], 0)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("未找到事件流", page)
        self.assertIn("events.jsonl", page)
        self.assertNotIn("<table>", page)

    def test_rotation_segments_are_read_too(self):
        """判据「轮转文件也要能看」: the live file plus ``.1``."""
        self.events(EVENT_ROWS, name="events.jsonl.1")
        self.events([{"at": "2026-12-01T02:00:00+00:00", "type": "run.completed"}])
        view = self.view()
        self.assertEqual(len(view["segments"]), 2)
        self.assertEqual([row["type"] for row in view["rows"]],
                         ["run.completed", "launcher.started", "session.bound",
                          "assignment.delivery", "route.decided", "run.started"])

    def test_the_displayed_count_is_not_the_scan_window_size(self):
        """A 150-row window renders 100 rows and says so; it must not claim 150."""
        rows = [{"at": f"2026-12-01T00:00:{index % 60:02d}+00:00",
                 "type": "run.started"} for index in range(150)]
        self.events(rows)
        view = self.view()
        self.assertEqual(view["count"], workbench_ui_events.LIMIT)
        self.assertEqual(view["matched"], 150)
        self.assertEqual(view["truncated"], 50)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("50 条匹配项未显示", page)

    def test_only_a_rotation_left_still_reads(self):
        """A stream whose live file was just rotated away is not missing."""
        self.events(EVENT_ROWS, name="events.jsonl.1")
        view = self.view()
        self.assertTrue(view["found"])
        self.assertEqual(view["count"], 5)


class TestAudit(Bench):
    """F3: the write ledger, both row shapes, newest first."""

    def test_both_row_shapes_project_onto_the_same_columns(self):
        """The live ledger holds ``who/task/out`` **and** ``role/repo/issue``."""
        self.ledger([LEGACY_ROW, ENGINE_ROW])
        view = self.audit_view()
        self.assertTrue(view["found"])
        self.assertEqual(view["shapes"], {"legacy": 1, "engine": 1})
        # ENGINE_ROW is 04:33+08:00 = 20:33Z on 11-30; LEGACY_ROW is 10:00+08:00
        # on 11-01 — so the engine row is the newer one and leads the table.
        engine, legacy = view["rows"][0], view["rows"][1]
        self.assertEqual(legacy["who"], "steward")
        self.assertEqual(legacy["task"], "t-1")
        self.assertEqual(legacy["out"], "盘 51%->50%")
        self.assertEqual(engine["who"], "pm")
        self.assertEqual(engine["task"], "owner/repo#153")
        self.assertTrue(engine["out"].startswith("cid:72"))
        self.assertEqual(engine["act"], "comment")

    def test_rows_are_newest_first_by_instant_not_by_file_order(self):
        """+08:00 09:00 is *earlier* than +00:00 02:00 — text order would lie."""
        self.ledger([
            {"t": "2026-12-01T09:00:00+08:00", "who": "a", "task": "early",
             "act": "x", "out": "", "ok": True, "tok": 0},
            {"t": "2026-12-01T02:00:00+00:00", "who": "b", "task": "late",
             "act": "y", "out": "", "ok": True, "tok": 0},
        ])
        view = self.audit_view()
        self.assertEqual([row["task"] for row in view["rows"]], ["late", "early"])

    def test_a_missing_ledger_says_not_found(self):
        """判据 3: 「没有这个文件」≠「台账里没有记录」."""
        view = self.audit_view()
        self.assertEqual(view["code"], "ledger_missing")
        page = workbench_ui_audit_page.render_audit(view)
        self.assertIn("未找到台账", page)
        self.assertNotIn("<table>", page)

    def test_an_ok_field_that_is_absent_is_not_a_failure(self):
        self.ledger([{"t": "2026-12-01T00:00:00+00:00", "who": "a", "task": "t",
                      "act": "x", "out": "", "tok": 0}])
        view = self.audit_view()
        self.assertIsNone(view["rows"][0]["ok"])
        page = workbench_ui_audit_page.render_audit(view)
        self.assertNotIn("失败", page)


class TestTailReader(unittest.TestCase):
    """判据 2: the reader never loads the whole stream."""

    def test_a_large_file_is_read_within_the_byte_budget(self):
        with TemporaryDirectory() as name:
            path = Path(name) / "events.jsonl"
            filler = "x" * 200
            with open(path, "w", encoding="utf-8") as handle:
                handle.writelines(json.dumps({"at": f"2026-01-01T00:00:{index % 60:02d}"
                                                     f"+00:00", "type": "run.started",
                                             "pad": filler}) + "\n" for index in range(20000))
            size = path.stat().st_size
            read = tail_mod.read_tail([path], limit=100, max_bytes=64 * 1024)
            self.assertGreater(size, 4 * 64 * 1024,
                               "夹具必须显著大于预算，否则这条测不出整读")
            self.assertLessEqual(read["read_bytes"], 64 * 1024)
            self.assertEqual(len(read["rows"]), 100)
            self.assertTrue(read["capped"], "预算到顶必须如实报告")
            self.assertEqual(read["head_partial"], 1, "中间起读的首行是半行")

    def test_a_torn_last_line_is_counted_not_hidden(self):
        with TemporaryDirectory() as name:
            path = Path(name) / "ledger.jsonl"
            path.write_text('{"t": "2026-12-01T00:00:00+00:00", "who": "a"}\n'
                            '{"t": "2026-12-01T00:01:00+00:00", "who": "b"}\n'
                            '{"t": "2026-12-0\n', encoding="utf-8")
            read = tail_mod.read_tail([path], limit=10)
            self.assertEqual(len(read["rows"]), 2)
            self.assertEqual(read["bad_lines"], 1)


class TestSurface(Bench):
    """判据 4 and 判据 1: the token, the host guard, and a GET that writes nothing."""

    def test_both_pages_and_apis_answer_with_the_token(self):
        self.events(EVENT_ROWS)
        self.ledger([LEGACY_ROW])
        server, token = self.serve()
        for path in ("/events", "/audit", "/api/events.json", "/api/audit.json"):
            code, body = self.get(server, path, token)
            self.assertEqual(code, 200, path)
            self.assertIn("events.jsonl" if "event" in path else "ledger.jsonl",
                          body, path)

    def test_without_the_token_the_pages_are_401_and_a_foreign_host_is_421(self):
        # Same middleware as #148/#152; this file's request helper takes the
        # token positionally and the host as a headers dict, so it is adapted
        # here rather than changed everywhere (#184).
        def get(server, path, *, token=None, host=None):
            return self.get(server, path, token or "wrong",
                            {"Host": host} if host else None)

        server, token = self.serve()
        assert_m3_guards(self, server, ("/events", "/audit"),
                         token=token, get=get, secret="owner/",
                         json_path="/api/events.json")

    def test_a_get_writes_nothing_across_the_whole_tree(self):
        """判据 1: 遍历后整树 (mtime_ns, size) 全等."""
        self.events(EVENT_ROWS)
        self.ledger([LEGACY_ROW, ENGINE_ROW])
        server, token = self.serve()
        self.get(server, "/events", token)          # seeds the cookie, if any
        before = page_support.tree(self.root)
        for path in ("/events", "/events?type=route", "/events?type=bogus",
                     "/audit", "/api/events.json", "/api/audit.json"):
            self.get(server, path, token)
        self.assertEqual(page_support.tree(self.root), before)

    def test_the_read_only_note_is_on_both_pages(self):
        self.events(EVENT_ROWS)
        self.ledger([LEGACY_ROW])
        server, token = self.serve()
        _code, events_page = self.get(server, "/events", token)
        self.assertIn("不触发任何动作", events_page)
        _code, audit_page = self.get(server, "/audit", token)
        self.assertIn("不追加、不改写、不清理", audit_page)


class TestRegistry(unittest.TestCase):
    """#150's rule: a page is one row in the registry, and nothing else."""

    def test_both_rows_reach_routes_pages_and_nav(self):
        from super_agent import workbench_ui_registry as registry
        from super_agent import workbench_ui_serve as serve_mod
        self.assertIn("/events", serve_mod.PAGES)
        self.assertIn("/audit", serve_mod.PAGES)
        self.assertIn("/api/events.json", serve_mod.JSONS)
        self.assertIn("/api/audit.json", serve_mod.JSONS)
        titles = {name: title for _path, title, name in registry.nav()}
        self.assertEqual(titles["events"], "事件流")
        self.assertEqual(titles["audit"], "操作审计")

    def test_serve_and_page_carry_no_page_name(self):
        """A row that leaked into a hard-coded list shows up here."""
        for module in (workbench_ui_serve, workbench_ui):
            text = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn('"/events"', text, module.__name__)
            self.assertNotIn('"/audit"', text, module.__name__)


class TestSecondRound(Bench):
    """The seven findings QA returned in 7292045188, each pinned by a case."""

    def setUp(self) -> None:
        super().setUp()
        self.events(EVENT_ROWS)
        self.ledger([LEGACY_ROW])

    # ------------------------------------------------------------ P0 (熔断)
    def test_an_unreadable_file_is_not_rendered_as_no_records(self):
        """P0-1: 文件存在但不可读 must be its own state, not an empty log.

        The first version returned ``0``/``""`` from two ``except OSError`` arms,
        so ``found=True``, ``code=""`` and ``read_bytes=60`` reached the page
        while nothing had been read (``fail_loud.md`` §2.3).
        """
        import builtins
        real_open = builtins.open

        def blocked(path, *args, **kwargs):
            if str(path).endswith(("events.jsonl", "ledger.jsonl")):
                raise PermissionError(13, "denied", str(path))
            return real_open(path, *args, **kwargs)

        builtins.open = blocked
        try:
            insp = workbench_ui_view.inspect(self.root)
            events_view = workbench_ui_events.events(insp)
            audit_view = workbench_ui_audit.audit(insp)
        finally:
            builtins.open = real_open

        self.assertEqual(events_view["code"], "events_unreadable")
        self.assertEqual(audit_view["code"], "ledger_unreadable")
        self.assertTrue(events_view["problem"])
        self.assertEqual(events_view["read_bytes"], 0,
                         "没读到一个字节就不能记 read_bytes")
        self.assertEqual(audit_view["read_bytes"], 0)
        events_page = workbench_ui_events_page.render_events(events_view)
        audit_page = workbench_ui_audit_page.render_audit(audit_view)
        self.assertIn('id="events-unreadable"', events_page)
        self.assertIn('id="ledger-unreadable"', audit_page)
        self.assertNotIn("<table>", events_page)
        self.assertNotIn("<table>", audit_page)

    # ------------------------------------------------------------ P1 · 4 条
    def test_an_empty_stream_says_so_without_claiming_not_found(self):
        """P1-1: 空文件是第三种状态，既不是「未找到」也不是「读取失败」."""
        self.events([])
        view = self.view()
        self.assertTrue(view["found"])
        self.assertEqual(view["code"], "")
        self.assertEqual(view["count"], 0)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn('class="empty">事件流是空文件（0 字节）', page)
        self.assertNotIn('id="events-missing"', page)
        self.assertNotIn('id="events-unreadable"', page)

    def test_the_two_byte_formatters_are_one_function(self):
        """P1-2: ``_bytes`` was byte-identical in both page modules."""
        from super_agent import workbench_ui_page
        self.assertEqual(workbench_ui_page.human_bytes(1024), "1.0 KB")
        self.assertEqual(workbench_ui_page.human_bytes(0), "0 字节")
        self.assertEqual(workbench_ui_page.human_bytes(None), "—")
        for module in (workbench_ui_events_page, workbench_ui_audit_page):
            self.assertFalse(hasattr(module, "_bytes"),
                             f"{module.__name__} 仍自带一份 _bytes")

    def test_the_value_flattener_is_one_function(self):
        """P1-3: ``_text`` existed twice, already drifted by a ``None`` guard."""
        from super_agent.workbench_ui_cell import flatten
        self.assertEqual(flatten(None), "")
        self.assertEqual(flatten([1, {"a": None}]), "[1, {a: }]")
        for module in (workbench_ui_events, workbench_ui_audit):
            self.assertFalse(hasattr(module, "_text"),
                             f"{module.__name__} 仍自带一份 _text")

    def test_a_read_starting_on_a_line_boundary_drops_nothing(self):
        """P1-4: 起读点落在行首时，首行是完整记录，不能当半行丢掉."""
        line = json.dumps({"at": "a", "type": "b"}) + "\n"
        path = self.root / "data" / "boundary.jsonl"
        path.write_text(line * 800, encoding="utf-8", newline="")
        per = len(line.encode())
        size = path.stat().st_size
        read = tail_mod.read_tail([path], limit=1000, max_bytes=size - 10 * per)
        self.assertTrue((size - (size - 10 * per)) % per == 0, "起读点必须正好在行首")
        self.assertEqual(len(read["rows"]), 790)
        self.assertEqual(read["head_partial"], 0)
        self.assertEqual(read["bad_lines"], 0)

    def test_a_read_starting_mid_line_drops_only_the_fragment(self):
        """The companion case: mid-line really is a fragment, and says so."""
        line = json.dumps({"at": "a", "type": "b"}) + "\n"
        path = self.root / "data" / "mid.jsonl"
        path.write_text(line * 800, encoding="utf-8", newline="")
        per = len(line.encode())
        size = path.stat().st_size
        read = tail_mod.read_tail([path], limit=1000,
                                  max_bytes=size - 10 * per - per // 2)
        self.assertEqual(len(read["rows"]), 789)
        self.assertEqual(read["head_partial"], 1)

    # ------------------------------------------------------------- P2 · 2 条
    def test_an_empty_ledger_is_not_described_as_unparsable(self):
        """P2-2: 0 字节的台账没有「行解析失败」这回事."""
        self.ledger([])
        view = self.audit_view()
        page = workbench_ui_audit_page.render_audit(view)
        self.assertIn("空文件（0 字节）", page)
        self.assertNotIn("没有可解析的记录行", page)

    def test_a_ledger_with_only_unparsable_lines_says_that_instead(self):
        path = self.root / "data" / "ledger.jsonl"
        path.write_text("not json\nstill not json\n", encoding="utf-8")
        view = self.audit_view()
        self.assertEqual(view["bad_lines"], 2)
        page = workbench_ui_audit_page.render_audit(view)
        self.assertIn("全部不是可解析的 JSON 对象", page)


class TestThirdRound(Bench):
    """The three findings of cid 7292403991, plus the SR's anti-repeat rule."""

    events = Bench.events
    ledger = Bench.ledger
    view = Bench.view
    audit_view = Bench.audit_view

    # --------------------------------------------------- P1: 共享模块，无副本
    def test_the_shared_helpers_exist_only_once(self):
        """P1: any helper two pages share lives in one module, name as a parameter.

        The AST comparison is the supervisor's own check (cid 7292460296): strip
        docstrings, unparse, and look for a second definition with the same body.
        Round 2's ``_read_failure`` differed by exactly one constant, which is why
        the rule was made standing.
        """
        import ast

        def bodies(path: Path) -> dict[str, str]:
            found = {}
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                if not isinstance(node, ast.FunctionDef):
                    continue
                body = node.body
                if body and isinstance(body[0], ast.Expr):
                    value = getattr(body[0], "value", None)
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        body = body[1:]
                found[node.name] = "\n".join(ast.unparse(stmt) for stmt in body)
            return found

        modules = [workbench_ui_events, workbench_ui_events_page,
                   workbench_ui_audit, workbench_ui_audit_page,
                   workbench_ui_states, tail_mod, workbench_ui_cell]
        seen: dict[str, list[str]] = {}
        for module in modules:
            for name, src in bodies(Path(module.__file__)).items():
                if src.strip():
                    seen.setdefault(src.strip(), []).append(
                        f"{Path(module.__file__).name}:{name}")
        shared = {where[0]: where for where in seen.values()
                  if len({item.split(":")[0] for item in where}) > 1}
        self.assertEqual(shared, {}, f"跨模块同形函数仍在：{shared}")

    def test_the_failure_wording_is_parameterised_not_duplicated(self):
        self.assertFalse(hasattr(workbench_ui_events, "_read_failure"))
        self.assertFalse(hasattr(workbench_ui_audit, "_read_failure"))
        self.assertIn("读不出 events.jsonl", tail_mod.failure_text(
            {"errors": [{"segment": "/x/events.jsonl", "reason": "boom"}],
             "segments_read": 0}, "events.jsonl"))
        self.assertEqual(tail_mod.failure_text(
            {"errors": [{"segment": "/x/e.1", "reason": "boom"}],
             "segments_read": 1}, "events.jsonl"), "")

    # ----------------------------------------------------- P2-1: 空态措辞一致
    def test_a_stream_of_unparsable_lines_does_not_claim_it_was_never_written(self):
        """P2-1: 「2 行不可解析」 proves it was written; saying otherwise is a lie."""
        (self.root / "data" / "events.jsonl").write_text("not json\n{broken:\n",
                                                         encoding="utf-8")
        view = self.view()
        self.assertEqual(view["bad_lines"], 2)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("文件被写过，但本页一行也认不出来", page)
        self.assertNotIn("还没往这个文件写过东西", page)

    def test_both_pages_read_their_empty_state_from_the_same_helper(self):
        for module in (workbench_ui_events_page, workbench_ui_audit_page):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertIn("states.empty_note", source,
                          f"{module.__name__} 应在共享 helper 上生成空态")
            self.assertIn("states.unreadable", source)

    # --------------------------------------------- P2-2: 坏轮转只遮自己
    def test_one_unreadable_rotation_does_not_hide_the_live_file(self):
        """P2-2: the readable live file must still be shown, with a note."""
        import builtins
        self.events([{"at": f"2026-12-01T00:00:0{index}+00:00",
                      "type": "route.decided"} for index in range(5)])
        self.events([{"at": "2026-11-30T00:00:00+00:00", "type": "run.started"}],
                    name="events.jsonl.1")
        real_open = builtins.open

        def blocked(path, *args, **kwargs):
            if str(path).endswith("events.jsonl.1"):
                raise PermissionError(13, "denied", str(path))
            return real_open(path, *args, **kwargs)

        builtins.open = blocked
        try:
            view = self.view()
        finally:
            builtins.open = real_open
        self.assertEqual(view["code"], "", "现行文件可读，不能整页判失败")
        self.assertEqual(view["count"], 5)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("route.decided", page)
        self.assertTrue(any("events.jsonl.1" in note
                            for note in view["segment_notes"]),
                        f"坏段必须出现在说明里：{view['segment_notes']}")
        self.assertIn("本次没有显示的", page)

    def test_nothing_readable_at_all_is_still_a_failure(self):
        """The P0 of round 1 must not regress into a quiet empty page."""
        import builtins
        self.events([{"at": "2026-12-01T00:00:00+00:00", "type": "run.started"}])
        real_open = builtins.open

        def blocked(path, *args, **kwargs):
            if str(path).endswith("events.jsonl"):
                raise PermissionError(13, "denied", str(path))
            return real_open(path, *args, **kwargs)

        builtins.open = blocked
        try:
            view = self.view()
        finally:
            builtins.open = real_open
        self.assertEqual(view["code"], "events_unreadable")
        self.assertEqual(view["read_bytes"], 0)
        page = workbench_ui_events_page.render_events(view)
        self.assertIn('id="events-unreadable"', page)
        self.assertNotIn("<table>", page)


class TestFourthRound(Bench):
    """The P0 of cid 7292968900: zero rows must still show what was not read."""

    events = Bench.events
    ledger = Bench.ledger
    view = Bench.view
    audit_view = Bench.audit_view

    def _blocked(self, *suffixes):
        import builtins
        real_open = builtins.open

        def blocked(path, *args, **kwargs):
            if str(path).endswith(suffixes):
                raise PermissionError(13, "denied", str(path))
            return real_open(path, *args, **kwargs)

        return real_open, blocked

    def test_a_zero_row_stream_still_names_the_rotation_it_could_not_read(self):
        """P0: 空态与「哪一段没读出」是两个问题，零行时两者都要出现。

        The round-3 page returned before ``_counts``, so ``segment_notes`` never
        reached the markup and the empty sentence went on claiming 「没写过」
        about a rotation that merely refused to open.
        """
        self.events([])
        self.events([{"at": "2026-11-30T00:00:00+00:00", "type": "run.started"}],
                    name="events.jsonl.1")
        real_open, blocked = self._blocked("events.jsonl.1")
        import builtins
        builtins.open = blocked
        try:
            view = self.view()
            page = workbench_ui_events_page.render_events(view)
        finally:
            builtins.open = real_open
        self.assertEqual(view["code"], "")
        self.assertEqual(view["count"], 0)
        self.assertTrue(view["segment_notes"])
        self.assertIn("本次没有显示的", page)
        self.assertIn("1 段没读出来", page)
        self.assertNotIn("还没往这个文件写过东西", page)
        self.assertNotIn("还没有记录过任何写操作", page)

    def test_a_zero_row_ledger_says_the_same(self):
        self.ledger([])
        self.ledger([{"t": "2026-11-30T00:00:00+00:00", "who": "a"}],
                    name="ledger.jsonl.1")
        real_open, blocked = self._blocked("ledger.jsonl.1")
        import builtins
        builtins.open = blocked
        try:
            view = self.audit_view()
            page = workbench_ui_audit_page.render_audit(view)
        finally:
            builtins.open = real_open
        self.assertIn("本次没有显示的", page)
        self.assertIn("1 段没读出来", page)
        self.assertNotIn("这个工作台还没有记录过任何写操作", page)

    def test_a_truly_empty_stream_still_says_it_was_never_written(self):
        """The counterpart: with nothing lost, 「没写过」 is the honest answer."""
        self.events([])
        view = self.view()
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("引擎还没往这个文件写过东西", page)
        self.assertNotIn("没读出来", page)

    def test_capped_and_fragment_notes_survive_the_zero_row_path(self):
        """The same early return also dropped ``capped`` and ``head_partial``."""
        self.events([])
        view = self.view()
        view["capped"] = True
        view["head_partial"] = 2
        page = workbench_ui_events_page.render_events(view)
        self.assertIn("字节预算", page)
        self.assertIn("首行是半行", page)


class TestFourthRoundP2(unittest.TestCase):
    """The two P2s: a guessed zero, and two constants nobody read."""

    def test_an_unreadable_size_is_not_reported_as_zero_bytes(self):
        from super_agent import workbench_ui_states as states
        page = states.empty_note("事件流", size="abc", bad_lines=0, kind="events")
        self.assertIn("size 读不出来", page)
        self.assertNotIn("0 字节", page)

    def test_an_unreadable_bad_line_count_is_not_reported_as_zero(self):
        from super_agent import workbench_ui_states as states
        page = states.empty_note("台账", size=10, bad_lines=None, kind="audit")
        self.assertIn("bad_lines 读不出来", page)

    def test_the_states_module_has_no_unused_constants(self):
        from super_agent import workbench_ui_states as states
        self.assertFalse(hasattr(states, "MISSING"),
                         "MISSING 从未被引用，不应继续存在")
        self.assertFalse(hasattr(states, "UNREADABLE"),
                         "UNREADABLE 只有 [1] 被用，已换成 UNREADABLE_HEADING")
        self.assertTrue(states.UNREADABLE_HEADING)


if __name__ == "__main__":
    unittest.main()
