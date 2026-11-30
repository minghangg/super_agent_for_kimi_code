"""#165 round 2: the supervisor's return wakes the **PM**, not itself.

P0-1 (QA cid 7295283411): the first delivery sent ``退回`` on
``event.agent.supervisor`` to ``_supervisor_sid()`` - the session that wrote the
message. ``_route_pm_frame`` is PM → SR by construction; a supervisor's return is
SR → PM. These tests drive a real ``Engine`` with a fake bus so the direction is
asserted on what actually left, not on a stand-in's opinion.

P0-2 and P1 live in ``test_iss165_envelope_state.py`` (the counter path).
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from iss165_support import KEY, PM, QA, REPO, SUPERVISOR, WORKER, LiveEngine, line

from super_agent import envelope, envelope_unknown
from super_agent.engine_parts import supervisor_signal


class TheReturnWakesThePM(unittest.TestCase):
    """Criterion 5: the frame goes **to the PM**, on the PM's event."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165w_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        self.index = {}
        self.body = line(SUPERVISOR, "退回")
        self.comment = {"id": 7261087437, "body": self.body}

    def _wake(self, body: str, cid: int = 7261087437) -> str:
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        comment = {"id": cid, "body": body}
        return supervisor_signal.wake(self.live.engine, self.index, KEY, 155,
                                      comment, env)

    def test_the_frame_goes_to_the_named_pm_not_the_supervisor(self):
        # P0-1: the first version sent on ``event.agent.supervisor`` to
        # ``_supervisor_sid()`` - the session that wrote the message.
        self.assertEqual(self._wake(self.body, 1), "tracked")
        self.assertEqual(len(self.live.sent), 1)
        event, payload = self.live.sent[0]
        self.assertEqual(event, "event.agent.project_pm")
        self.assertEqual(payload["sid"], "session_pm_live")
        self.assertNotEqual(payload["sid"], "session_supervisor_live")

    def test_the_frame_says_what_came_back(self):
        self._wake(self.body, 2)
        _event, payload = self.live.sent[0]
        self.assertIn("退回", payload["text"])
        self.assertEqual(payload["signal"], "supervisor_reject")

    def test_a_close_wakes_the_pm_too(self):
        self._wake(line(SUPERVISOR, "收口"), 3)
        _event, payload = self.live.sent[0]
        self.assertIn("收口", payload["text"])

    def test_the_same_comment_is_sent_at_most_once(self):
        self._wake(self.body, 4)
        self._wake(self.body, 4)
        self.assertEqual(len(self.live.sent), 1)

    def test_a_supervisor_addressed_to_itself_sends_nothing(self):
        # The loop #140 closed: the only reader would be the author.
        body = line(SUPERVISOR, "退回", notify=SUPERVISOR)
        self._wake(body, 5)
        self.assertEqual(self.live.sent, [])

    def test_no_pm_leaves_a_person_row_and_no_frame(self):
        (self.root / "sessions.json").write_text("{}", encoding="utf-8")
        body = "[supervisor-x]-[退回]-[nobody-key]-[lwa]-[6] x"
        self._wake(body, 6)
        self.assertEqual(self.live.sent, [])
        rows = (self.index.get("issues", {}).get(KEY) or {}).get("needs_person")
        self.assertIsNotNone(rows, "无 PM 时必须有给人看的一行，不能静默")


class NoDoubleWake(unittest.TestCase):
    """The measured regression: one comment must not ring two frames."""

    def test_a_delivery_a_review_and_a_dispatch_stay_silent(self):
        for who, action in ((WORKER, "完工"), (QA, "退回"),
                            (PM, "派单"), (SUPERVISOR, "派单")):
            with self.subTest(action=action):
                env = envelope.legacy_map(line(who, action), repo=REPO,
                                          issue=155, cid=1)
                self.assertEqual(supervisor_signal.signal(env), "")


class MismatchLog(unittest.TestCase):
    """Criteria 6c/6d on the production path."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165m_")
        self.addCleanup(tmp.cleanup)
        self.live = LiveEngine(Path(tmp.name))
        self.path = self.live.engine.store.root / envelope_unknown.LOG_NAME

    def test_the_same_defect_is_written_once(self):
        for cid in (10, 11, 12):
            body = line(WORKER, "裁决")
            env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
            supervisor_signal.record_mismatch(
                self.live.engine, env, KEY, {"id": cid, "body": body}, "logged")
        rows = envelope_unknown.today_rows(self.path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["who_role"], "worker")
        self.assertEqual(rows[0]["do"], "裁决")

    def test_a_receipt_writes_no_row(self):
        body = line(WORKER, "接单")
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=3)
        supervisor_signal.record_mismatch(
            self.live.engine, env, KEY, {"id": 3, "body": body}, "logged")
        self.assertEqual(envelope_unknown.today_rows(self.path), [])

    def test_the_log_stamp_matches_the_day_the_counter_reads(self):
        # P1: a UTC stamp in a local-time counter never matches before 08:00.
        body = line(WORKER, "裁决")
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=4)
        supervisor_signal.record_mismatch(
            self.live.engine, env, KEY, {"id": 4, "body": body}, "logged")
        rows = envelope_unknown.today_rows(self.path)
        stamp = str(rows[0]["at"])
        self.assertNotIn("+00:00", stamp, "日志要用本地时间，与 _date_of 同口径")
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        self.assertEqual(envelope_unknown.count_today(self.path, today), 1)




if __name__ == "__main__":
    unittest.main()
