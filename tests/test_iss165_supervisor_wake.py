"""#165: the supervisor's return wakes **this thread's PM**, and only a real one.

Three rounds, one file, because they are one path:

* **round 2** (QA cid 7295283411 P0-1): the first delivery sent ``退回`` on
  ``event.agent.supervisor`` to ``_supervisor_sid()`` - the session that wrote
  the message. ``_route_pm_frame`` is PM → SR by construction; a supervisor's
  return is SR → PM;
* **round 3 边界 1** (SR cid 7295948198): the title was trusted. Anyone typing
  ``[supervisor-…]-[退回]-…`` got a frame, delivered wherever the ``notify``
  segment pointed;
* **round 3 边界 2**: that ``notify`` segment was used as a grant rather than a
  request, so it could name another project's PM.

These tests drive a real ``Engine`` with a fake bus, so the assertions are about
what actually left the process, not a stand-in's opinion. The counter path
(``delivery_tick``) lives in ``test_iss165_envelope_state.py``.
"""
from __future__ import annotations

import json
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
        # The title must name a key that is **this thread's** PM: the scope of
        # ``owner/lwa#155`` is ``lwa``, and the random tail is what makes the
        # name a key rather than a guess.
        self.pm_key = "pm-lwa-3f7c1a90"
        self.body = line(SUPERVISOR, "退回", notify=self.pm_key)
        self.comment = {"id": 7261087437, "body": self.body}

    def _wake(self, body: str, cid: int = 7261087437,
              session_key: str = SUPERVISOR) -> str:
        # ``session_key`` is the author's claim, and since round 3 边界 1 it is
        # what the gate reads - the title alone proves nothing.
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        comment = {"id": cid, "body": body, "session_key": session_key}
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
        self._wake(line(SUPERVISOR, "收口", notify=self.pm_key), 3)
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
        # No PM binding **and** no resolvable named key: nobody to tell.
        (self.root / "sessions.json").write_text(json.dumps(
            {SUPERVISOR: {"id": "session_supervisor_live"}}), encoding="utf-8")
        body = "[supervisor-6186a44d]-[退回]-[nobody-key]-[lwa]-[6] x"
        self._wake(body, 6)
        self.assertEqual(self.live.sent, [])
        rows = (self.index.get("issues", {}).get(KEY) or {}).get("needs_person")
        self.assertTrue(rows, "无 PM 时必须有给人看的一行，不能静默")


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
        # The criterion is "the log and the counter agree on which day it is",
        # not "the suffix is not +00:00". A runner in UTC writes `+00:00` for
        # local time, so asserting the literal offset asserted the machine's
        # time zone (#209 r3 class 2). Compare the parsed offset against the
        # local one instead: that holds on every zone, including UTC.
        parsed = datetime.fromisoformat(stamp)
        self.assertIsNotNone(parsed.tzinfo, stamp)
        self.assertEqual(parsed.utcoffset(),
                         datetime.now().astimezone().utcoffset(),
                         f"日志要用本地时间，实际 {stamp}")
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        self.assertEqual(envelope_unknown.count_today(self.path, today), 1)




class TheTitleIsNotTheIdentity(unittest.TestCase):
    """Round 3 边界 1: a title is text; the session key is the claim.

    The forgery the QA reproduced (cid 7295904990) typed a supervisor title from
    a worker session and got a frame delivered. Every other route already
    refuses this - ``_pm_verified``, ``_review_verified`` and
    ``_escalation_from_supervisor`` - and this one had no gate at all.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165f_")
        self.addCleanup(tmp.cleanup)
        self.live = LiveEngine(Path(tmp.name))

    def _wake(self, session_key: str, body: str, cid: int = 1) -> str:
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        return supervisor_signal.wake(
            self.live.engine, {}, KEY, 155,
            {"id": cid, "body": body, "session_key": session_key}, env)

    def test_a_worker_session_writing_a_supervisor_title_sends_nothing(self):
        self._wake(WORKER, line(SUPERVISOR, "退回"), 900)
        self.assertEqual(self.live.sent, [])

    def test_the_refusal_is_a_named_event(self):
        self._wake(WORKER, line(SUPERVISOR, "退回"), 901)
        path = self.live.engine.store.events_path
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        events = [r for r in rows
                  if r.get("type") == "route.supervisor_signal_forged"]
        self.assertTrue(events, "伪造必须留一条具名事件，不能静默")

    def test_no_session_key_at_all_sends_nothing(self):
        # A body-only claim is exactly the shape §6 forbids.
        body = line(SUPERVISOR, "退回")
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=902)
        supervisor_signal.wake(self.live.engine, {}, KEY, 155,
                               {"id": 902, "body": body}, env)
        self.assertEqual(self.live.sent, [])

    def test_a_bare_supervisor_key_without_a_tail_is_refused(self):
        # ``supervisor-demo`` is guessable; the tail is the credential.
        self._wake("supervisor", "[supervisor]-[退回]-[pm-lwa]-[lwa]-[903] x", 903)
        self.assertEqual(self.live.sent, [])

    def test_a_real_supervisor_key_is_accepted(self):
        # The gate must not block the legitimate case.
        self._wake(SUPERVISOR, line(SUPERVISOR, "退回", notify=PM), 904)
        self.assertEqual(len(self.live.sent), 1)
        self.assertEqual(self.live.sent[0][0], "event.agent.project_pm")


class TheRecipientMustBeThisThreadsPm(unittest.TestCase):
    """Round 3 边界 2: the ``notify`` segment is a request, not a grant."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165r_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        # A second project's PM, resolvable but not this thread's.
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions["pm-other-11111111"] = {"id": "session_pm_other"}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")

    def _wake(self, notify: str, cid: int = 1, index: dict | None = None):
        body = line(SUPERVISOR, "退回", notify=notify)
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        supervisor_signal.wake(
            self.live.engine, {} if index is None else index, KEY, 155,
            {"id": cid, "body": body, "session_key": SUPERVISOR}, env)

    def test_a_named_foreign_pm_is_refused_not_redirected(self):
        # SR cid 7295948198 边界 2: 跨项目 ⇒ 零帧 + 落 needs_person.
        self._wake("pm-other-11111111", 910)
        self.assertEqual(self.live.sent, [],
                         "点名别家 PM 必须零帧，不许改投")

    def test_the_refusal_is_recorded_as_a_person_row(self):
        index = {}
        body = line(SUPERVISOR, "退回", notify="pm-other-11111111")
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=912)
        supervisor_signal.wake(
            self.live.engine, index, KEY, 155,
            {"id": 912, "body": body, "session_key": SUPERVISOR}, env)
        rows = (index.get("issues", {}).get(KEY) or {}).get("needs_person") or []
        self.assertTrue(rows, "被拒的收件人必须落一行")
        self.assertIn("recipient", rows[0]["reason"])

    def test_a_named_key_that_is_not_a_pm_is_refused(self):
        state, sid, detail = supervisor_signal.scoped_recipient(
            self.live.engine, KEY, 155, {"notify": WORKER})
        self.assertEqual(state, "refused")
        self.assertEqual(sid, "")
        self.assertTrue(detail)

    def test_this_threads_named_pm_is_honoured(self):
        state, sid, detail = supervisor_signal.scoped_recipient(
            self.live.engine, KEY, 155, {"notify": PM})
        self.assertEqual(state, "ok")
        self.assertEqual(sid, "session_pm_live")
        self.assertEqual(detail, "")

    def test_no_recipient_leaves_a_person_row(self):
        # The thread has no PM binding, and the title names no live key either:
        # nobody to tell. (``No Notify`` is a different answer and lives in
        # ``SilenceIsNotAFailure`` - it must NOT leave a row.)
        (self.root / "sessions.json").write_text(json.dumps(
            {SUPERVISOR: {"id": "session_supervisor_live"}}), encoding="utf-8")
        index = {}
        body = "[supervisor-6186a44d]-[退回]-[pm-gone-11111111]-[lwa]-[911] x"
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=911)
        supervisor_signal.wake(self.live.engine, index, KEY, 155,
                               {"id": 911, "body": body,
                                "session_key": SUPERVISOR}, env)
        self.assertEqual(self.live.sent, [])
        rows = (index.get("issues", {}).get(KEY) or {}).get("needs_person") or []
        self.assertTrue(rows, "没有收件人必须落一行给人看")


class TheDefaultDeploymentAgreesWithEscalation(unittest.TestCase):
    """Round 4 边界 1: the same author, one answer.

    ``config_defaults`` ships ``supervisor_keys: ["supervisor"]`` - a key with
    no random tail. Round 3 required a tail, so on that machine ``告警`` called
    the author real and ``退回`` called it a forgery, and the event log recorded
    the true author as ``route.supervisor_signal_forged``. The gate now uses
    ``authored_by`` (sid comparison), the same rule ``_escalation_from_supervisor``
    applies.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165d_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # ``LiveEngine`` writes exactly these two entries; the point of this
        # class is that the supervisor key is the **bare** ``supervisor`` the
        # default config ships, with no random tail.
        self.live = LiveEngine(self.root, supervisor_sid="session_sup",
                               supervisor_key="supervisor")

    def test_a_bare_supervisor_key_is_recognised(self):
        self.assertTrue(supervisor_signal.sender_verified(
            self.live.engine, {"session_key": "supervisor"}))

    def test_the_escalation_rule_answers_the_same_way(self):
        # The whole point: two routes, two questions, one author.
        # ``_escalation_from_supervisor`` answers "would this ring its author?"
        # and it says **True** here - that is the same recognition this gate
        # must produce, not a disagreement.
        comment = {"session_key": "supervisor", "body": "x"}
        self.assertTrue(supervisor_signal.sender_verified(
            self.live.engine, comment))
        self.assertTrue(self.live.engine._escalation_from_supervisor(
            {}, comment), "自环判定认这个作者，唤醒判定必须同样认")

    def test_a_bare_key_delivers_the_frame(self):
        body = "[supervisor]-[退回]-[" + PM + "]-[lwa]-[970] x"
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=970)
        supervisor_signal.wake(self.live.engine, {}, KEY, 155,
                               {"id": 970, "body": body,
                                "session_key": "supervisor"}, env)
        self.assertEqual(len(self.live.sent), 1,
                         "默认配置下真 supervisor 必须能投帧")
        self.assertEqual(self.live.sent[0][1]["sid"], "session_pm_live")

    def test_a_key_of_another_sid_is_still_forged(self):
        # The sid comparison must not become "any key is fine".
        self.assertFalse(supervisor_signal.sender_verified(
            self.live.engine, {"session_key": WORKER}))

    def test_the_title_alone_is_still_not_an_identity(self):
        # ``authored_by`` is fed ``session_key`` only; the body is never a
        # fallback, or a worker typing a supervisor title would certify itself.
        self.assertFalse(supervisor_signal.sender_verified(
            self.live.engine, {"body": "[supervisor]-[退回]-[pm]-[lwa] x"}))


class SilenceIsNotAFailure(unittest.TestCase):
    """Round 4 边界 2: ``No Notify`` is a decision, not an error.

    ``issue_cli`` documents it as the legal way to say "tell nobody", and
    ``markers.wants_notify`` is the one rule for it. Round 3 looked it up as a
    session key, missed, and filed 「某主管点名了错误的会话」 for a deliberate
    silence - writing 「没有」 as 「出错」.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165n_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        self.index = {}

    def _wake(self, notify: str, cid: int = 972):
        body = line(SUPERVISOR, "退回", notify=notify)
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        supervisor_signal.wake(
            self.live.engine, self.index, KEY, 155,
            {"id": cid, "body": body, "session_key": SUPERVISOR}, env)

    def test_no_notify_sends_nothing(self):
        self._wake("No Notify")
        self.assertEqual(self.live.sent, [])

    def test_no_notify_leaves_no_person_row(self):
        # The assertion the QA failed on: a decision is not a defect.
        self._wake("No Notify")
        rows = (self.index.get("issues", {}).get(KEY) or {}).get(
            "needs_person") or []
        self.assertEqual(rows, [], "No Notify 不该在待办队列里留一条")

    def test_no_notify_is_recorded_as_silence(self):
        self._wake("No Notify")
        path = self.live.engine.store.events_path
        kinds = [json.loads(line).get("type") for line in
                 path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertIn("route.supervisor_signal_silent", kinds)
        self.assertNotIn("route.supervisor_signal_recipient_refused", kinds)

    def test_a_named_pm_still_delivers(self):
        # The silence branch must not swallow the normal case.
        self._wake(PM)
        self.assertEqual(len(self.live.sent), 1)


if __name__ == "__main__":
    unittest.main()
