"""#163: a notice the breaker drops leaves a record, and the record is not a queue.

The defect this file pins: ``enqueue_delivery`` tripped the breaker and returned
0 without writing anything anywhere. The notice vanished -- no ``pending`` entry,
no ``stats["undelivered"]`` bump, no ``delivery_undelivered.log`` row -- so the
front page's 「0 异常」 meant "the queue I can see is empty", not "nothing was
lost". On 2026-11-29 that hid #81's M3 notice for 203 minutes.

Six properties, one test each (mapped to the ticket's hard criteria):

1. a drop writes one row per notice, ``reason=breaker`` ......... ``test_a_drop...``
2. ``breaker_dropped`` counts exactly what was dropped ........... ``test_the_count...``
3. the breaker still stops the thread ........................... ``test_the_breaker...``
4. the two counters are separate facts .......................... ``test_the_two...``
5. the page shows the number and turns red above zero .......... ``test_the_page...``
6. the normal path stays quiet ................................. ``test_no_trip...``

Plus the two properties that keep the record from becoming a resend: the retry
reader skips these rows, and it does not freeze its offset on them. Both are
tested here because both are how "log the drop" silently turns into "send it
anyway" or into "never retry anything again".
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from super_agent import decide_watch as dw
from super_agent import delivery_counters, workbench_ui_delivery
from super_agent.decide_watch_parts import breaker_ledger

REPO = "owner/lwa"
KEY = f"{REPO}#999"


class Fixture(unittest.TestCase):
    """An isolated state root; nothing here can reach production paths."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="iss163_")
        root = Path(self.tmp.name)
        self.state, self.ws, self.fix = root / "state", root / "ws", root / "fix"
        for directory in (self.state, self.ws, self.fix):
            directory.mkdir(parents=True, exist_ok=True)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: dw.configure(dw.DecideWatchConfig()))
        (self.fix / "sessions.json").write_text(
            json.dumps({"pm-lwa": {"id": "session_pm_fixture"}}), encoding="utf-8")
        (self.fix / "issue_sessions.json").write_text("{}", encoding="utf-8")
        ledger = self.fix / "ledger.jsonl"
        ledger.write_text("", encoding="utf-8")
        self.sends = []
        self.sinks = []
        self.addCleanup(setattr, dw, "DELIVERY_SINK", None)
        dw.DELIVERY_SINK = self.sinks
        dw.configure(dw.DecideWatchConfig(
            state_root=self.state, workspace_root=self.ws,
            session_script=self.ws / "session_client.py", event_source=object(),
            heartbeat=lambda name, extra: None,
            inject_event=lambda path, body, port=0: None,
            ps_json=lambda script, timeout=60.0: (0, {}, ""),
            windowless_python=lambda: (sys.executable, ""),
            probe_session=lambda sid: (True, {"sid": sid}),
            send_transport=self._transport,
            self_test_root=root / "selftest",
            fixture_sessions_path=self.fix / "sessions.json",
            fixture_bind_path=self.fix / "issue_sessions.json",
            fixture_ledger_path=ledger,
            delivery_state_path=self.state / "delivery_watch_state.json",
            delivery_stats_path=self.state / "delivery_watch_stats.jsonl",
            delivery_log_path=self.state / "delivery_watch.log",
            undelivered_path=self.state / "delivery_undelivered.log",
            sessions_path=self.fix / "sessions.json",
            bind_path=self.fix / "issue_sessions.json",
            ledger_path=ledger,
            health_state_path=self.state / "supervisor_health_state.json",
            cursor_path=self.state / "decide_watch_cursor.json",
            log_path=self.state / "decision_watch.log",
            lock_path=self.state / "decide_watch.lock",
        ))

    def _transport(self, sid, text, timeout=60.0):
        self.sends.append((sid, text))

    # ------------------------------------------------------------- helpers
    def rec(self, evidence: str, issue: int = 999, now: float = 1000.0) -> dict:
        return {"v": 1, "project": "lwa", "repo": REPO, "issue": issue,
                "worker_name": "wk-selftest", "worker_session": "",
                "pm_key": "pm-lwa", "pm_sid": "", "kind": "comment",
                "evidence": evidence, "ledger_line": 1,
                "detected_ts": now, "dl_id": f"dl-{evidence}"}

    def fresh(self, now: float = 1000.0) -> dict:
        """A state with the full day's counter template, as ``_stats`` builds it."""
        st = dw._default_state()
        st["baseline_established"] = True
        st["stats"] = {"date": dw._date_of(now), "hits": 0, "nudges": 0,
                       "summaries": 0, "dedup_skips": 0, "merged": 0,
                       "escalations": 0, "undelivered": 0, "false_pos": 0,
                       "missed": 0, "no_evidence": 0, "parse_errors": 0,
                       "breaker_dropped": 0}
        dw.save_delivery_state(st)
        return st

    def log_rows(self) -> list[dict]:
        path = dw._delivery_paths()["undelivered"]
        if not path.is_file():
            return []
        rows = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                rows.append(json.loads(raw))
        return rows

    def breaker(self, st: dict, *, now: float = 1000.0, count: int = 3) -> None:
        """Trip the breaker by hand, then drop ``count`` notices through it."""
        st.setdefault("breakers", {})[KEY] = {
            "date": dw._date_of(now), "count": dw.DELIVERY_MAX_PER_DAY + 1,
            "enabled": False}
        for i in range(count):
            self.assertEqual(
                dw.enqueue_delivery(st, self.rec(f"cid:drop-{i}"), dry=True,
                                    now=now + i), 0)


class TestDropLeavesARecord(Fixture):
    """Criteria 1, 3 and 6: the record exists, and the breaker is unchanged."""

    def test_a_drop_writes_one_breaker_row_per_notice(self):
        st = self.fresh()
        self.breaker(st, count=3)
        rows = [row for row in self.log_rows() if row.get("reason") == "breaker"]
        self.assertEqual(len(rows), 3, "每条被丢的提醒都要有自己的行，不能只写汇总")
        self.assertEqual([row["rec"]["evidence"] for row in rows],
                         ["cid:drop-0", "cid:drop-1", "cid:drop-2"])
        first = rows[0]
        self.assertEqual(first["key"], KEY, "key＝口味键，能与熔断计数对上")
        self.assertEqual(first["assignment_id"], "", "rec 没有 assignment_id 时留空，不编造")
        self.assertEqual(first["cid"], "")

    def test_the_row_says_which_notice_it_was(self):
        """``at``/``key``/``cid`` must be enough to trace one notice."""
        st = self.fresh()
        self.breaker(st, count=1)
        row = self.log_rows()[0]
        self.assertIsInstance(row["at"], str)
        self.assertIsInstance(row["t"], float)
        self.assertEqual(row["rec"]["evidence"], "cid:drop-0")
        self.assertEqual(row["key"], KEY)
        self.assertEqual(row["rec"]["worker_name"], "wk-selftest")
        self.assertEqual(row["cid"], "", "cid:drop-0 不是数字 cid，不许编造")

    def test_a_numeric_cid_is_extracted_from_the_evidence(self):
        st = self.fresh()
        st["breakers"][KEY] = {"date": dw._date_of(1000.0),
                               "count": dw.DELIVERY_MAX_PER_DAY + 1,
                               "enabled": False}
        dw.enqueue_delivery(st, self.rec("cid:7012345678;title:[wk]-[完工]"),
                            dry=True, now=1000.0)
        self.assertEqual(self.log_rows()[0]["cid"], "7012345678")

    def test_the_breaker_still_stops_the_thread(self):
        """Criterion 3: 停发至次日 0 点 is untouched -- only the record is new."""
        st = self.fresh()
        self.breaker(st, count=2)
        self.assertEqual(st["breakers"][KEY]["enabled"], False)
        self.assertEqual(st["breakers"][KEY]["count"], dw.DELIVERY_MAX_PER_DAY + 1)
        self.assertEqual(self.sinks, [], "被丢的提醒一条都不许发出去")
        self.assertEqual(dw.DELIVERY_MAX_PER_DAY, 20)

    def test_a_trip_by_count_drops_the_notice_that_tripped_it(self):
        """The 21st notice trips the breaker *and* is dropped -- and recorded."""
        st = self.fresh()
        st["stats"] = {"date": dw._date_of(1000.0), "breaker_dropped": 0}
        for i in range(dw.DELIVERY_MAX_PER_DAY + 1):
            dw.enqueue_delivery(st, self.rec(f"cid:trip-{i}"), dry=True,
                                now=1000.0 + i)
        rows = [row for row in self.log_rows() if row.get("reason") == "breaker"]
        self.assertEqual(len(rows), 1, "触发熔断的那一条也是被丢的一条")
        self.assertEqual(rows[0]["rec"]["evidence"],
                         f"cid:trip-{dw.DELIVERY_MAX_PER_DAY}")

    def test_no_trip_means_no_record_and_zero(self):
        """Criterion 6: the normal path stays quiet."""
        st = self.fresh()
        self.assertEqual(dw.enqueue_delivery(st, self.rec("cid:ok"), dry=True,
                                             now=1000.0), 1)
        self.assertEqual(self.log_rows(), [])
        self.assertEqual((st.get("stats") or {}).get("breaker_dropped"), 0)
        self.assertEqual(len(self.sinks), 1)


class TestCount(Fixture):
    """Criteria 2 and 4: the count is exact, it resets by day, and it is its own fact."""

    def test_the_count_matches_what_was_dropped(self):
        st = self.fresh()
        self.breaker(st, count=3)
        self.assertEqual(st["stats"]["breaker_dropped"], 3)

    def test_the_count_resets_on_the_next_day(self):
        st = self.fresh(now=1000.0)
        self.breaker(st, count=2, now=1000.0)
        self.assertEqual(st["stats"]["breaker_dropped"], 2)
        dw.stats_roll(st, 1000.0 + 86400, dry=True)
        self.assertEqual(st["stats"]["breaker_dropped"], 0)
        self.assertEqual(st["stats"]["date"], dw._date_of(1000.0 + 86400))

    def test_the_two_counters_are_separate_facts(self):
        """Criterion 4: 重试耗尽 and 熔断丢弃 never share a field."""
        st = self.fresh()
        self.breaker(st, count=2)
        self.assertEqual(st["stats"]["breaker_dropped"], 2)
        self.assertEqual(st["stats"]["undelivered"], 0)

        # 走真实「无可用收件人」分支：本单的 PM 会抛，收件人解析返回空。
        st2 = self.fresh()
        st2["stats"]["breaker_dropped"] = 0
        with mock.patch.object(dw, "resolve_recipients", return_value=[]):
            self.assertEqual(
                dw._send_delivery(st2, self.rec("cid:nopm"), dry=True, now=1000.0), 0)
        self.assertEqual(st2["stats"]["undelivered"], 1, "重试耗尽只记 undelivered")
        self.assertEqual(st2["stats"]["breaker_dropped"], 0, "熔断丢弃不受它影响")

    def test_dedup_skips_is_not_the_breaker_counter(self):
        """The ticket's first pitfall: ``dedup_skips`` keeps its own meaning."""
        st = self.fresh()
        self.breaker(st, count=2)
        self.assertEqual(st["stats"]["breaker_dropped"], 2)
        self.assertEqual(st["stats"]["dedup_skips"], 2,
                         "熔断跳过仍记 dedup_skips（语义不变），但不是新计数")
        # 两条真去重跳过，熔断丢弃不变 ⇒ 两个数必须分开走。
        dw.enqueue_delivery(st, self.rec("cid:drop-0"), dry=True, now=1000.0)
        self.assertEqual(st["stats"]["dedup_skips"], 3)
        self.assertEqual(st["stats"]["breaker_dropped"], 2,
                         "精确键去重不增加熔断丢弃数")


class TestTheRecordIsNotAQueue(Fixture):
    """留痕不是补发：the retry reader must skip these rows, and not stall on them."""

    def test_the_retry_reader_skips_breaker_rows(self):
        st = self.fresh(now=1000.0)
        self.breaker(st, count=2, now=990.0)
        self.sinks.clear()
        before = st["stats"]["nudges"]
        dw.retry_undelivered(st, dry=True, now=1000.0)
        self.assertEqual(self.sinks, [], "留痕行不许被重发——本单只加留痕，不加恢复")
        self.assertEqual(st["stats"]["nudges"], before)

    def test_a_breaker_row_does_not_freeze_the_retry_cursor(self):
        """The regression this design exists to prevent.

        ``retry_undelivered`` breaks at the first row whose ``enqueued_ts`` is not
        older than the tick. A breaker row carrying the tick's own timestamp
        would therefore sit at the head of the file forever and every genuine
        row behind it would never be retried -- silently, which is the same class
        of bug as the one being fixed.
        """
        st = self.fresh(now=1000.0)
        self.breaker(st, count=1, now=1000.0)
        path = dw._delivery_paths()["undelivered"]
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": 500.0, "enqueued_ts": 500.0, "rec": {
                "v": 1, "repo": REPO, "issue": 999, "project": "lwa",
                "worker_name": "wk", "worker_session": "", "pm_key": "pm-lwa",
                "pm_sid": "", "kind": "comment", "evidence": "cid:retry-me",
                "ledger_line": 7, "detected_ts": 500.0,
                "dl_id": "dl-retry-me"}}, ensure_ascii=False) + "\n")
        self.sinks.clear()
        st["undelivered_offset"] = 0
        dw.retry_undelivered(st, dry=True, now=1000.0)
        self.assertEqual(len(self.sinks), 1, "留痕行后面那条真未投递必须被重试到")
        self.assertIn("cid:retry-me", self.sinks[0]["text"])

    def test_an_explicit_zero_timestamp_is_honoured(self):
        """``enqueued_ts: 0`` must not fall back to ``t`` (that is the freeze)."""
        row = json.dumps({"t": 1000.0, "enqueued_ts": 0, "reason": "breaker"})
        self.assertEqual(dw._undelivered_ts(row), 0.0)
        legacy = json.dumps({"t": 1000.0})
        self.assertEqual(dw._undelivered_ts(legacy), 1000.0)


class TestPage(Fixture):
    """Criterion 5: the number is on the page, and red when it is not zero."""

    def state_file(self, **stats) -> None:
        payload = {"v": 1, "baseline_established": True, "pending": {},
                   "stats": {"date": "2026-11-30", **stats}}
        (self.state / workbench_ui_delivery.STATE_NAME).write_text(
            json.dumps(payload), encoding="utf-8")

    def alert(self, doc=None):
        return workbench_ui_delivery.alert(
            self.state.parent, doc or {}, self.fix / "agent.json")

    def test_the_page_carries_the_number(self):
        self.state_file(breaker_dropped=3)
        view = self.alert()
        self.assertEqual(view["breaker_dropped_today"], 3)
        self.assertTrue(view["breaker_dropped_red"])

    def test_zero_is_not_red(self):
        self.state_file(breaker_dropped=0)
        view = self.alert()
        self.assertEqual(view["breaker_dropped_today"], 0)
        self.assertFalse(view["breaker_dropped_red"])

    def test_a_state_without_the_key_is_unknown_not_zero(self):
        self.state_file()
        view = self.alert()
        self.assertIsNone(view["breaker_dropped_today"])
        self.assertFalse(view["breaker_dropped_red"])
        self.assertTrue(any("breaker_dropped" in reason for reason in view["reasons"]))

    def test_the_log_reports_breaker_rows_apart_from_the_queue(self):
        self.state_file(breaker_dropped=1)
        path = self.state / workbench_ui_delivery.LOG_NAME
        path.write_text(
            json.dumps({"t": 1.0, "enqueued_ts": 0, "reason": "breaker",
                        "rec": {"repo": REPO, "issue": 999,
                                "evidence": "cid:dropped"}}) + "\n"
            + json.dumps({"t": 2.0, "enqueued_ts": 2.0,
                          "rec": {"repo": REPO, "issue": 998,
                                  "evidence": "cid:queued"}}) + "\n",
            encoding="utf-8")
        log = self.alert()["log"]
        self.assertEqual(log["lines"], 1, "队列只数会被重试的行")
        self.assertEqual(log["breaker_lines"], 1, "留痕行单独数")
        self.assertIn("cid:queued", log["last"])
        self.assertIn("cid:dropped", log["breaker_last"])


class TestEndToEnd(Fixture):
    """Production path, both halves: the watch writes, the page reads.

    The unit tests above each hold one side still. This one does not: it drops
    notices through ``enqueue_delivery``, saves the state the way
    ``delivery_tick`` does, then asks the real page renderer what a person would
    see. That is the only way to catch the two halves agreeing on a field name
    that neither of them alone would miss.
    """

    def setUp(self):
        super().setUp()
        from super_agent import (  # noqa: F401
            agent_config,
            workbench_ui_config,
            workbench_ui_home_page,
            workbench_ui_view,
        )

        self.page_root = self.state.parent / "wb"
        (self.page_root / "config").mkdir(parents=True, exist_ok=True)
        (self.page_root / "data").mkdir(parents=True, exist_ok=True)
        for name in ("state", "handoff", "archive", "backups", "trash", "auth"):
            (self.page_root / name).mkdir(exist_ok=True)
        self.doc = {"schema_version": 1, "role": "supervisor",
                    "mode": "observe", "paths": {"state_dir": "data"},
                    "github": {"source": "none"}}
        self.cfg_path = self.page_root / "config" / "agent.json"
        self.cfg_path.write_text(json.dumps(self.doc), encoding="utf-8")
        (self.page_root / "allowlist.json").write_text(
            json.dumps({"schema_version": 1, "projects": {}}), encoding="utf-8")
        (self.page_root / "data" / "index.json").write_text(
            json.dumps({"version": 1, "meta": {}, "issues": {},
                        "assignments": {}}), encoding="utf-8")
        self._page = (workbench_ui_view, workbench_ui_home_page)
        import os
        self._saved = os.environ.pop("SAFKC_AGENT_CONFIG", None)

    def tearDown(self):
        import os
        if self._saved is not None:
            os.environ["SAFKC_AGENT_CONFIG"] = self._saved
        super().tearDown()

    def test_dropped_notices_reach_the_front_page(self):
        st = self.fresh()
        self.breaker(st, count=3)
        target = self.state / workbench_ui_delivery.STATE_NAME
        dw.configure(dw.DecideWatchConfig(**{
            **dw._cfg().__dict__,
            "delivery_state_path": target,
            "undelivered_path": self.state / workbench_ui_delivery.LOG_NAME}))
        dw.save_delivery_state(st)

        doc = {"paths": {"state_dir": str(self.state)}}
        alert = workbench_ui_delivery.alert(self.page_root, doc, self.cfg_path)
        self.assertEqual(alert["breaker_dropped_today"], 3)
        self.assertTrue(alert["breaker_dropped_red"])
        self.assertTrue(alert["log"]["exists"], "留痕文件必须已被写入")
        self.assertEqual(alert["log"]["breaker_lines"], 3)
        self.assertEqual(alert["log"]["lines"], 0, "留痕行不进重试队列")
        self.assertFalse(alert["log"]["last"], "队列里没有会被重试的行")

        view = dict(alert)
        view.update({"ok": True, "found": True})
        page = (self._page[1])._delivery(view)
        self.assertIn("熔断丢弃 N 条（今日）", page)
        self.assertIn('role="alert"', page)
        self.assertIn("3 条交付提醒被熔断丢弃", page)
        self.assertIn('class="error"', page, "N>0 必须标红")


class TestSharedReader(unittest.TestCase):
    """``delivery_counters`` is the one parser both readers use."""

    def test_absent_state_is_none_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            value, problem = delivery_counters.dropped_in_file(
                Path(tmp) / "missing.json")
        self.assertIsNone(value)
        self.assertTrue(problem)

    def test_stats_without_the_key_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(json.dumps({"stats": {"date": "2026-11-30"}}),
                            encoding="utf-8")
            value, problem = delivery_counters.dropped_in_file(path)
        self.assertIsNone(value)
        self.assertIn("#163", problem)

    def test_report_entry_is_the_published_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(json.dumps({"stats": {"breaker_dropped": 4}}),
                            encoding="utf-8")
            entry = delivery_counters.report_entry(path)
        self.assertEqual(entry, {"value": 4, "problem": ""})

    def test_breaker_ledger_row_is_skippable_and_unenqueueable(self):
        row = breaker_ledger.row({"repo": REPO, "issue": 1, "evidence": "cid:x"},
                                 1000.0)
        self.assertEqual(row["enqueued_ts"], 0)
        self.assertTrue(breaker_ledger.is_breaker_row(row))
        self.assertFalse(breaker_ledger.is_breaker_row({"rec": {}}))


if __name__ == "__main__":
    unittest.main()
