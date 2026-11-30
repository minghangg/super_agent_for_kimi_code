"""C2–C4 of ``/health`` plus the read-only measurement (#150).

Criteria here:

1. a GET writes nothing, measured on the whole tree.
5. missing data reads 「未读到」 and prints no number.

C2 sessions, C3 rotations, C4 heartbeats each get their own case, including
the three facts a table alone would get wrong: the liveness caveat, the
single-pass rotation scan, and a heartbeat pid that is not the engine's.
"""
from __future__ import annotations

import json
import re
import time
import unittest
import urllib.error
import urllib.request

from health_support import ROOT, Health, section_tag

from super_agent import (
    workbench_ui_health,
    workbench_ui_health_files,
    workbench_ui_health_page,
)


class TestMissing(Health):
    """Criterion 5: missing data reads「未读到」and prints no number."""

    def test_a_missing_count_prints_a_dash_not_none(self):
        """QA 7274062593 P2-2: ``str(None)`` put the word ``None`` in a table.

        ``health.read()``'s ``blank()`` fills ``active_assignments`` with ``0``,
        so the normal path cannot reach this: the gap is in the renderer, and
        the case therefore drives the renderer with the snapshot shape a caller
        could hand it. Criterion 5's rule is that an unknown never borrows a
        number's clothing — ``None`` is not even a number, which is why ``0``
        stays ``"0"`` and this prints 「—」.
        """
        html = workbench_ui_health_page._engine({
            "found": True, "verdict": "healthy", "pid": 1, "alive": True,
            "started_at": "11-30 10:00", "last_loop_at": "11-30 10:01",
            "last_loop_age_s": 20.0, "mode": "observe", "degraded": False,
            "last_error": "", "level": "ok",
            "commit": {"head": "6ad7b11", "comparison": "match", "hint": ""},
            "config": {"path": "config/agent.json", "mtime": "11-30 09:00",
                       "restart_pending": False, "problem": ""},
        })
        self.assertNotIn("None", html)
        self.assertIn("<dt>活动 Assignment</dt><dd>—</dd>", html)

    def test_a_recorded_zero_still_prints_zero(self):
        """The other half: ``0`` is an answer and must not become 「—」."""
        self.health(active_assignments=0)
        self.assertIn("<dt>活动 Assignment</dt><dd>0</dd>", self.page())

    def test_a_deleted_health_file_says_unread_and_never_pid_zero(self):
        page = self.page()                       # no health.json written at all
        self.assertIn("未读到", page)
        self.assertIn("state--unknown", page)
        self.assertNotIn("pid 0", page)
        self.assertNotIn(section_tag("engine", "ok"), page)

    def test_the_view_reports_not_found_rather_than_defaults(self):
        block = self.view()["engine"]
        self.assertFalse(block["found"])
        self.assertEqual(block["level"], "unknown")
        self.assertIn("problem", block)

    def test_a_missing_sessions_file_is_red_and_not_zero_sessions(self):
        self.health()
        block = self.view()["sessions"]
        self.assertFalse(block["ok"])
        self.assertIsNone(block["total"])
        page = self.page()
        self.assertIn("sessions.json", page)
        self.assertNotIn("0 个会话", page)

    def test_a_missing_heartbeat_directory_is_unread(self):
        self.health()
        block = self.view()["heartbeats"]
        self.assertFalse(block["ok"])
        self.assertIn("heartbeat", block["problem"])

    def test_a_missing_event_stream_is_unread(self):
        self.health()
        block = self.view()["rotations"]
        self.assertFalse(block["ok"])
        self.assertIn("events.jsonl", block["problem"])


class TestHeartbeats(Health):
    """C4: iso, age, pid — and a pid that is not the engine's is red."""

    def test_a_matching_pid_is_fine(self):
        self.health()
        for name in workbench_ui_health.HEARTBEAT_NAMES:
            self.heartbeat(name)
        block = self.view()["heartbeats"]
        self.assertTrue(block["ok"])
        self.assertTrue(all(row["pid_matches"] for row in block["rows"]))
        self.assertIn(section_tag("heartbeat", "ok"), self.page())

    def test_a_foreign_pid_is_red_in_the_page(self):
        self.health()
        for name in workbench_ui_health.HEARTBEAT_NAMES:
            self.heartbeat(name)
        self.heartbeat("decide", pid=999999)
        block = self.view()["heartbeats"]
        decide = next(row for row in block["rows"] if row["name"] == "decide")
        self.assertFalse(decide["pid_matches"])
        page = self.page()
        self.assertIn(section_tag("heartbeat", "bad"), page)
        self.assertIn("不是当前引擎的 pid", page)

    def test_an_absent_party_is_named_without_inventing_a_time(self):
        self.health()
        self.heartbeat("decide")
        block = self.view()["heartbeats"]
        missing = [row for row in block["rows"] if not row["found"]]
        self.assertEqual(len(missing), 2)
        record = self.page()
        self.assertIn("没有 heartbeat/delivery.json", record)

    def test_a_heartbeat_age_comes_from_ts(self):
        self.health()
        self.heartbeat("decide", ts=time.time() - 120)
        row = next(row for row in self.view()["heartbeats"]["rows"]
                   if row["name"] == "decide")
        self.assertGreaterEqual(row["age_s"], 119)
        self.assertIn("分钟前", self.page())


class TestRotations(Health):
    """C3: one scan finds the keys; ``collect`` runs only for those."""

    def test_only_keys_with_a_rotation_are_collected(self):
        self.health()
        self.events([
            {"seq": 1, "type": "session.created", "sid": "session_a"},
            {"seq": 2, "type": "session.rotated", "key": "wk-demo-1", "role": "wk",
             "from_sid": "session_a", "to_sid": "session_b",
             "at": "2026-11-30T10:00:00+00:00"},
            {"seq": 3, "type": "session.rotated", "key": "pm-demo-2", "role": "pm",
             "from_sid": "session_c", "to_sid": "session_d",
             "at": "2026-11-30T11:00:00+00:00"},
        ])
        block = self.view()["rotations"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["keys"], ["wk-demo-1", "pm-demo-2"])
        self.assertEqual(len(block["rows"]), 2)
        page = self.page()
        self.assertIn("wk-demo-1", page)
        self.assertIn("非实时", page)

    def test_an_event_stream_without_rotations_is_no_record_not_zero(self):
        self.health()
        self.events([{"seq": 1, "type": "session.created", "sid": "session_a"}])
        block = self.view()["rotations"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["rows"], [])
        page = self.page()
        self.assertIn("无记录", page)

    def test_the_scan_deduplicates_one_key_rotated_twice(self):
        rows = [{"seq": 1, "type": "session.rotated", "key": "wk-demo-1"},
                {"seq": 2, "type": "session.rotated", "key": "wk-demo-1"}]
        self.assertEqual(workbench_ui_health_files.rotation_keys(rows), ["wk-demo-1"])


class TestSessions(Health):
    """C2: the table carries the caveat it cannot answer."""

    def test_the_page_says_it_does_not_judge_liveness(self):
        self.health()
        self.sessions({"wk-demo-1": {"id": "session_abcdef123456",
                                     "updated": "2026-11-07T10:00", "note": ""}})
        block = self.view()["sessions"]
        self.assertFalse(block["alive_known"])
        page = self.page()
        self.assertIn("本页不判断存活", page)
        self.assertIn("abcdef12", page, "sid 只显示前 8 位")

    def test_rows_sort_newest_first(self):
        self.health()
        self.sessions({
            "old": {"id": "session_1", "updated": "2026-11-01T10:00"},
            "new": {"id": "session_2", "updated": "2026-11-29T10:00"},
        })
        keys = [row["key"] for row in self.view()["sessions"]["rows"]]
        self.assertEqual(keys, ["new", "old"])

    def test_a_bare_string_entry_does_not_crash_the_table(self):
        self.health()
        self.sessions({"legacy": "session_1234567890"})
        block = self.view()["sessions"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["rows"][0]["sid8"], "12345678")


class TestReadOnly(Health):
    """Criterion 1: a GET writes nothing, measured on the whole tree."""

    def test_get_on_every_health_route_leaves_the_tree_identical(self):
        self.health()
        self.sessions({"wk-demo-1": {"id": "session_a", "updated": "2026-11-29T10:00"}})
        self.events([])
        self.heartbeat("decide")
        server, token = self.serve()
        before = self.tree()
        for path in ("/health", "/api/health.json", "/", "/deployment"):
            status, _body = self.get(server, path, token)
            self.assertEqual(status, 200, path)
        self.assertEqual(before, self.tree(),
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(self.tree()) ^ set(before))))

    def test_the_health_page_needs_the_token_like_every_other_route(self):
        server, _token = self.serve()
        url = f"http://127.0.0.1:{server.server_address[1]}/health"
        try:
            urllib.request.urlopen(url, timeout=10)
            self.fail("没有令牌不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 401)

    def test_the_json_carries_the_four_blocks(self):
        self.health()
        server, token = self.serve()
        status, body = self.get(server, "/api/health.json", token)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        for key in ("engine", "sessions", "rotations", "heartbeats"):
            self.assertIn(key, payload)

    def test_no_element_id_is_published_twice(self):
        """Four unreadable blocks must not share one ``id``.

        ``warnings()`` hard-codes ``id="warn-<level>"``; using it once per block
        put four sections with the same id on one page, and every
        ``aria-labelledby`` resolved to the first — three blocks would announce
        another block's reason. The page builds its own paragraph instead, and
        this pins the result: duplicate ids are invisible to every other check.
        """
        page = self.page()                       # every source missing
        ids = re.findall(r'id="([^"]+)"', page)
        self.assertGreaterEqual(len(ids), 4, ids)
        self.assertEqual(sorted(ids), sorted(set(ids)),
                         "同一页出现了重复 id：" +
                         str(sorted({i for i in ids if ids.count(i) > 1})))

    def test_an_unreadable_block_is_red_not_grey(self):
        """Criterion 5 asks for red: a grey note reads as a footnote."""
        page = self.page()
        for name in ("engine", "heartbeat", "rotation", "session"):
            self.assertIn(section_tag(name, "unknown"), page)
        self.assertIn("state--unknown { border: 2px solid var(--ui-bad)",
                      (ROOT / "super_agent" / "workbench_ui_style.py").read_text(
                          encoding="utf-8"))

    def test_the_page_is_one_document_with_one_h1(self):
        self.health()
        self.sessions({"a": {"id": "session_a", "updated": "2026-11-29T10:00"}})
        page = self.page()
        self.assertIn('<html lang="zh-CN">', page)
        self.assertEqual(page.count("<h1>"), 1)
        self.assertEqual(page.count("<table>"), page.count("<caption>"))
        self.assertNotIn("<script", page)


if __name__ == "__main__":
    unittest.main()
