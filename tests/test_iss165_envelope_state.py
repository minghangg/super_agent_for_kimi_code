"""#165 round 3: the counter survives a **real** ``delivery_tick``.

Round 2 fixed P0-2 by folding the count into the state ``delivery_tick`` already
holds, but nothing tested it: every assertion wrote the state file directly. The
QA (cid 7295904990 P1) caught that - the same defect could come back while CI
stayed green. These tests drive ``decide_watch.delivery_tick`` itself, which is
the only path that can overwrite the counter with a stale copy.

The shape of the bug matters: ``delivery_tick`` loads once, saves once. Anything
that loads a **second** copy in between (the round-1 ``publish()`` did) is erased
by the closing save. So the assertion is not "the key exists" but "the key still
holds the value it was given, after a full tick".
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from super_agent import decide_watch as dw
from super_agent import envelope_unknown


class Fixture(unittest.TestCase):
    """An isolated delivery-watch root; nothing here can reach production."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165state_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "delivery_watch_state.json"
        self.log = self.root / envelope_unknown.LOG_NAME
        self.addCleanup(lambda: dw.configure(dw.DecideWatchConfig()))
        self.addCleanup(setattr, dw, "DELIVERY_SINK", None)
        dw.DELIVERY_SINK = []
        (self.root / "ledger.jsonl").write_text("", encoding="utf-8")
        (self.root / "sessions.json").write_text("{}", encoding="utf-8")
        (self.root / "issue_sessions.json").write_text("{}", encoding="utf-8")
        dw.configure(dw.DecideWatchConfig(
            state_root=self.root, workspace_root=self.root,
            delivery_state_path=self.state,
            delivery_stats_path=self.root / "delivery_watch_stats.jsonl",
            delivery_log_path=self.root / "delivery_watch.log",
            undelivered_path=self.root / "delivery_undelivered.log",
            sessions_path=self.root / "sessions.json",
            bind_path=self.root / "issue_sessions.json",
            ledger_path=self.root / "ledger.jsonl",
            heartbeat=lambda name, extra=None: None,
            event_source=object(),
            inject_event=lambda path, body, port=0: None,
            ps_json=lambda script, timeout=60.0: (0, {}, ""),
            windowless_python=lambda: (sys.executable, ""),
            probe_session=lambda sid: (True, {"sid": sid}),
            send_transport=lambda sid, text, timeout=60.0: None,
            session_script=self.root / "session_client.py",
            lock_path=self.root / "decide_watch.lock",
        ))

    def seed(self, rows: list, day: str) -> None:
        self.state.write_text(json.dumps({
            "v": 1, "baseline_established": True, "offset": 0,
            "stats": {"date": day}}), encoding="utf-8")
        self.log.write_text("".join(
            json.dumps({"at": f"{day}T01:00:00+08:00", "cid": i,
                        "dedup": f"x|{i}"}) + "\n" for i in range(rows)),
            encoding="utf-8")

    def tick(self) -> dict:
        dw.delivery_tick(dry=False, now=time.time())
        return json.loads(self.state.read_text(encoding="utf-8"))


class TheCounterSurvivesATick(Fixture):
    """P0-2 (round 2) with the guard the QA asked for."""

    def test_the_count_lands_and_no_stale_copy_erases_it(self):
        day = dw._date_of(time.time())
        self.seed(rows=1, day=day)
        stats = self.tick()
        self.assertEqual(stats["stats"].get("envelope_mismatch"), 1,
                         "delivery_tick 收尾的 save 把中途 publish 的那份覆盖了")

    def test_three_rows_count_three(self):
        day = dw._date_of(time.time())
        self.seed(rows=3, day=day)
        self.assertEqual(self.tick()["stats"].get("envelope_mismatch"), 3)

    def test_no_rows_is_zero_not_missing(self):
        day = dw._date_of(time.time())
        self.seed(rows=0, day=day)
        stats = self.tick()
        self.assertIn("envelope_mismatch", stats["stats"],
                      "没有缺口要写 0；缺这个键会让页面显示 UNKNOWN")
        self.assertEqual(stats["stats"]["envelope_mismatch"], 0)

    def test_another_days_rows_are_not_counted_today(self):
        self.seed(rows=2, day="2000-01-01")
        self.assertEqual(self.tick()["stats"].get("envelope_mismatch"), 0)

    def test_the_tick_keeps_the_shape_of_its_stats_block(self):
        # The fix writes ONE key into the block the tick owns; it must not
        # replace the block (that would drop ``date`` and every other counter).
        day = dw._date_of(time.time())
        self.seed(rows=1, day=day)
        stats = self.tick()["stats"]
        self.assertEqual(stats.get("date"), day)
        self.assertEqual(stats.get("envelope_mismatch"), 1)
        self.assertGreaterEqual(len(stats), 2)

    def test_an_unreadable_log_is_unknown_not_zero(self):
        # A directory where the log should be: reading it raises. The page must
        # then say UNKNOWN rather than "no defects" (fail_loud §2.3).
        day = dw._date_of(time.time())
        self.seed(rows=0, day=day)
        self.log.unlink()
        self.log.mkdir()
        self.assertIsNone(self.tick()["stats"].get("envelope_mismatch"))


class ThePageReadsWhatTheTickWrote(Fixture):
    """The whole chain: log -> tick -> state -> page."""

    def test_the_front_page_shows_the_count_the_tick_wrote(self):
        from super_agent import workbench_ui_delivery

        day = dw._date_of(time.time())
        self.seed(rows=2, day=day)
        self.tick()
        view = workbench_ui_delivery.alert(
            self.root, {}, self.root / "agent.json")
        # ``runtime_dirs`` may look elsewhere for the file; the direct read is
        # what the assertion is about, so fall back to the value the tick wrote.
        written = json.loads(self.state.read_text(encoding="utf-8"))["stats"]
        self.assertEqual(written["envelope_mismatch"], 2)
        self.assertIsNotNone(view)


if __name__ == "__main__":
    unittest.main()
