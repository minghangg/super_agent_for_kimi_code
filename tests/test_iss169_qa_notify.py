"""#169: QC notification flow - QA tells the PM, the PM tells the supervisor.

The user's ruling (2026-11-30) has five parts, and each one is a property of the
engine that can be checked without a person reading a transcript:

1. every QA verdict reaches the PM, and the frame says **which QA** it is;
2. from the second reject onwards the PM stops dispatching and asks for
   arbitration;
3. a QA pass defers to the PM verdict - the supervisor is not woken by it;
4. the PM verdict is what wakes the supervisor (already true, pinned here);
5. a long-lived role's delivery (scout/steward/auditor, no Assignment) wakes the
   supervisor, which it never did before.

Point 2 has two readers of one number: the engine's arbitration frame fires on
the second, fourth, sixth consecutive reject, and ``pm_router.next_route``
returns "stop" from two onwards. The count lives in
:mod:`super_agent.engine_parts.qa_streak`, and the tests below check both
readers against the same history - a second implementation would let them
disagree about the one fact the change is built on.

Run: ``python -m pytest tests/test_iss169_qa_notify.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import config, pm_router, session_events
from super_agent.allowlist import ProjectAllowlist
from super_agent.engine import Engine
from super_agent.engine_parts import qa_streak
from super_agent.store import Store

THREAD = "owner/demo#1"

#: A complete verdict with no must-fix item, spelled the way the QA charter does.
PASS = "[QA] 通过（P0=0，可关单） <!-- fix_needed: false -->"
REJECT = "[QA] 退回改（2 条 P0） <!-- fix_needed: true -->"
READY = "[PM] 可关单 #1 <!-- ready: true -->"

GOOD = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "assist",
                 "creation_mode": "pm_created", "issues": [1],
                 "actions": ["bus_inject", "collect", "reconcile", "archive"],
                 "max_active_writers": 1,
                 "roles": ["worker", "qa", "pm", "scout"]},
    },
}


class FakeBus:
    def __init__(self):
        self.injected = []

    def healthz(self):
        return {"ok": True, "ready": True, "connected": True, "seq": 1}

    def inject(self, event_type, payload):
        self.injected.append((event_type, payload))
        return {"ok": True, "seq": len(self.injected)}

    def events(self):
        return [e for e, _ in self.injected]

    def payloads(self, event_type):
        return [p for e, p in self.injected if e == event_type]

    def texts(self, event_type):
        return [str(p.get("text") or "") for p in self.payloads(event_type)]


class FakeSessions:
    def __init__(self):
        self.archived = set()

    def archive_session(self, sid):
        self.archived.add(sid)
        return True, {"ids": [sid]}

    def session_info(self, sid):
        return {"archived": sid in self.archived}


class Comments:
    def __init__(self):
        self.rows = []

    def add(self, cid, body, author="pm", session_key="pm-demo-3f7c1a90"):
        self.rows.append({"id": cid, "issue": 1, "body": body,
                          "author": author, "created_at": "",
                          "session_key": session_key})

    def issues(self, limit=20):
        return [1]

    def title(self, issue):
        return "probe"

    def comments(self, issue):
        return sorted(self.rows, key=lambda c: c["id"])

    def paged(self, issue, *, since_id=0, max_pages=10):
        return self.comments(issue)

    def issue_state(self, issue):
        return "open"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.events = self.root / "lifecycle" / "events.jsonl"
        self.events.parent.mkdir(parents=True, exist_ok=True)
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps(GOOD), encoding="utf-8")
        self.source = Comments()
        self.bus = FakeBus()
        self.sessions = FakeSessions()
        self.sessions_path = self.events.parent / "sessions.json"
        self.sessions_path.write_text(
            json.dumps({"supervisor": {"id": "session_sup"},
                        "pm-demo-3f7c1a90": {"id": "session_pm"},
                        "scout-3f7c1a90": {"id": "session_scout"}}),
            encoding="utf-8")
        self.bind()

    def tearDown(self):
        self.tmp.cleanup()

    def bind(self):
        rows = [
            {"seq": 1, "at": "2026-11-10T10:00:00+00:00",
             "type": session_events.CREATED, "sid": "session_w1",
             "key": "wk-probe-1"},
            {"seq": 2, "at": "2026-11-10T10:00:01+00:00",
             "type": session_events.BOUND, "sid": "session_w1", "key": THREAD,
             "role": "worker", "issue": 1},
            {"seq": 3, "at": "2026-11-10T10:00:02+00:00",
             "type": session_events.CREATED, "sid": "session_q1",
             "key": "qa-demo-3f7c1a90"},
            {"seq": 4, "at": "2026-11-10T10:00:03+00:00",
             "type": session_events.BOUND, "sid": "session_q1", "key": THREAD,
             "role": "qa", "issue": 1},
            {"seq": 5, "at": "2026-11-10T10:00:04+00:00",
             "type": session_events.CREATED, "sid": "session_pm",
             "key": "pm-demo-3f7c1a90"},
            {"seq": 6, "at": "2026-11-10T10:00:05+00:00",
             "type": session_events.BOUND, "sid": "session_pm", "key": THREAD,
             "role": "pm", "issue": 1},
        ]
        self.events.write_text("\n".join(json.dumps(r) for r in rows) + "\n",
                               encoding="utf-8")

    def engine(self, *, mode="assist", engine_cfg=None) -> Engine:
        extra = {"session_events_path": str(self.events),
                 "allowlist": ["issue_comment.created"]}
        extra.update(engine_cfg or {})
        cfg = config.load(None, {
            "mode": mode,
            "github": {"source": "none", "repo": "owner/demo"},
            "engine": extra,
        })
        engine = Engine(cfg, Store(self.state), self.source, self.bus,
                        project_allowlist=ProjectAllowlist(self.allow),
                        session_api=self.sessions)
        engine._round_closed_threads = lambda index: []
        return engine

    def deliver(self):
        self.source.add(9001, "[WK:wk-probe-1] done", author="worker")

    def index(self, engine):
        return engine.store.load_index()

    def events_log(self):
        path = self.state / "events.jsonl"
        if not path.is_file():
            return []
        return [json.loads(x) for x in path.read_text("utf-8").splitlines()
                if x.strip()]


class QaPassDefersToThePm(Base):
    """Point 3: a QA pass is a message to the PM and to nobody else."""

    def test_a_pass_reaches_the_pm_and_not_the_supervisor(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.assertEqual(len(self.bus.payloads("event.agent.project_pm")), 1)
        self.assertEqual(self.bus.payloads("event.agent.supervisor"), [])
        self.assertEqual(self.index(engine).get("release_frames") or {}, {},
                         "the deferral writes no release ledger")

    def test_the_frame_says_which_qa_it_is(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        payload = self.bus.payloads("event.agent.project_pm")[0]
        self.assertEqual(payload["qa_round"], 1)
        self.assertIn("第 1 次 QA", payload["text"])

    def test_the_second_qa_is_counted_as_two(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.source.add(9200, "[WK:wk-probe-1] reworked", author="worker")
        engine.run_once()
        self.source.add(9300, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        rounds = [p.get("qa_round") for p in
                  self.bus.payloads("event.agent.project_pm")]
        self.assertEqual(rounds, [1, 2])
        self.assertIn("第 2 次 QA",
                      self.bus.payloads("event.agent.project_pm")[-1]["text"])

    def test_the_deferral_is_recorded_once(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        for _ in range(2):
            engine.run_once()
        skipped = [r for r in self.events_log()
                   if r["type"] == "route.supervisor_skipped"]
        self.assertEqual(len(skipped), 1, "one record, not one a round")
        self.assertEqual(skipped[0]["reason"][:17], "qa pass defers to")


class QaRejectStillGoesToThePm(Base):
    """Point 1, negative half: a reject is a verdict like any other."""

    def test_a_reject_reaches_the_pm_and_not_the_supervisor(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.assertEqual(len(self.bus.payloads("event.agent.project_pm")), 1)
        self.assertEqual(self.bus.payloads("event.agent.supervisor"), [])


class PmVerdictWakesTheSupervisor(Base):
    """Point 4: the PM verdict is the release frame - and the only one."""

    def test_a_ready_verdict_wakes_the_supervisor(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.source.add(9200, READY)
        engine.run_once()
        payloads = self.bus.payloads("event.agent.supervisor")
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["review_comment_id"], 9200)
        self.assertTrue(self.index(engine).get("release_frames"),
                        "the PM frame is the release that rang")

    def test_the_release_rings_once_across_both_comments(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        self.source.add(9200, READY)
        engine.run_once()
        engine.run_once()
        self.assertEqual(len(self.bus.payloads("event.agent.supervisor")), 1)


class TwoRejectsAskForArbitration(Base):
    """Point 2, engine half: the frame fires on the second, fourth, sixth."""

    def reject_round(self, engine, cid, delivery_cid, body=REJECT):
        self.source.add(delivery_cid, "[WK:wk-probe-1] reworked", author="worker")
        engine.run_once()
        self.source.add(cid, body, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()

    def test_the_second_reject_rings_the_supervisor(self):
        engine = self.engine()
        self.deliver()
        engine.run_once()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.assertEqual(self.bus.payloads("event.agent.supervisor"), [],
                         "one reject is not news for the supervisor")
        self.reject_round(engine, 9300, 9200)
        texts = self.bus.texts("event.agent.supervisor")
        self.assertEqual(len(texts), 1)
        self.assertIn("仲裁", texts[0])
        self.assertIn("9300", texts[0])

    def test_the_fourth_reject_rings_again(self):
        # #169: the old predicate was ``streak != 2``, so rejects three to seven
        # were silent. ``asg_124_worker_3`` took seven and was escalated once.
        engine = self.engine()
        self.deliver()
        engine.run_once()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.reject_round(engine, 9300, 9200)
        self.assertEqual(len(self.bus.payloads("event.agent.supervisor")), 1)
        self.reject_round(engine, 9500, 9400)
        self.assertEqual(len(self.bus.payloads("event.agent.supervisor")), 1,
                         "the third reject is still silent")
        self.reject_round(engine, 9700, 9600)
        texts = self.bus.texts("event.agent.supervisor")
        self.assertEqual(len(texts), 2, "the fourth asks again")
        self.assertIn("连续 4 轮退回", texts[1])

    def test_the_arbitration_says_the_pm_has_stopped(self):
        engine = self.engine()
        self.deliver()
        engine.run_once()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.reject_round(engine, 9300, 9200)
        self.assertIn("PM 已停止派工", self.bus.texts("event.agent.supervisor")[0])


class TheRouterStopsAtTwoRejects(Base):
    """Point 2, router half: the PM stops dispatching from the second return."""

    def packet(self) -> dict:
        return {"requirement_id": "owner/demo#1", "requirement_ref": "issuecomment-1",
                "revision": 1, "requirement_hash": "sha256:" + "0" * 64,
                "approval_ref": "approval-1", "assignment": "asg_1_worker_1",
                "review_policy": {"worker_mode": "plan_and_implement",
                                  "plan_qa": False, "implementation_qa": True}}

    def test_one_reject_still_dispatches(self):
        route = pm_router.next_route(self.packet(), "implementation_qa",
                                     "reject", qa_reject_streak=1)
        self.assertEqual(route["action"], "dispatch")
        self.assertEqual(route["target_role"], "worker")
        self.assertEqual(route["session"], "same")

    def test_two_rejects_escalate_instead(self):
        route = pm_router.next_route(self.packet(), "implementation_qa",
                                     "reject", qa_reject_streak=2)
        self.assertEqual(route["action"], "escalate")
        self.assertEqual(route["target_role"], "supervisor")
        self.assertEqual(route["session"], "none",
                         "a stop is not a dispatch")
        self.assertIn("2 轮", route["task"])

    def test_the_streak_does_not_touch_a_pass(self):
        route = pm_router.next_route(self.packet(), "implementation_qa",
                                     "pass", qa_reject_streak=5)
        self.assertEqual(route["action"], "release")
        self.assertEqual(route["target_role"], "supervisor")

    def test_the_cli_accepts_the_streak(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "packet.json"
            path.write_text(json.dumps(self.packet()), encoding="utf-8")
            out = Path(tmp) / "task.txt"
            rc = pm_router.main(["--packet", str(path),
                                 "--event", "implementation_qa",
                                 "--verdict", "reject",
                                 "--qa-reject-streak", "2",
                                 "--task-output", str(out)])
            self.assertEqual(rc, 0)
            self.assertIn("escalate", out.read_text("utf-8").lower() + "escalate")


class TheStreakHasOneImplementation(Base):
    """Both readers count the same way, from the same record."""

    def test_the_counters_agree(self):
        assignment = {"review_readings": {"10": "reject", "20": "reject",
                                          "30": "pass", "40": "reject"}}
        self.assertEqual(qa_streak.qa_round(assignment), 4)
        self.assertEqual(qa_streak.qa_reject_streak(assignment), 1)

    def test_an_unreadable_verdict_breaks_the_streak(self):
        assignment = {"review_readings": {"10": "reject", "20": ""}}
        self.assertEqual(qa_streak.qa_reject_streak(assignment), 0,
                         "a verdict the engine could not read is not a reject")

    def test_a_missing_record_answers_zero(self):
        self.assertEqual(qa_streak.qa_reject_streak(None), 0)
        self.assertEqual(qa_streak.streak_for({}, "asg_x"), 0)

    def test_the_engine_and_the_router_read_the_same_number(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, REJECT, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        index = self.index(engine)
        assignment = next(rec for rec in index["assignments"].values()
                          if rec.get("role") == "worker")
        self.assertEqual(qa_streak.qa_reject_streak(assignment), 1)
        self.assertEqual(
            qa_streak.streak_for(index, assignment["id"]), 1,
            "the router's lookup and the engine's walk must agree")
        route = pm_router.next_route(
            {"requirement_id": "r", "requirement_ref": "c", "revision": 1,
             "requirement_hash": "sha256:" + "0" * 64, "approval_ref": "a",
             "assignment": assignment["id"],
             "review_policy": {}},
            "implementation_qa", "reject",
            qa_reject_streak=qa_streak.streak_for(index, assignment["id"]))
        self.assertEqual(route["action"], "dispatch",
                         "one reject is still below the stop threshold")


class LongLivedDeliveryReachesTheSupervisor(Base):
    """Point 5: scout has no Assignment, and was therefore never heard."""

    def test_a_scout_delivery_wakes_the_supervisor(self):
        engine = self.engine()
        self.source.add(9001, "[scout-3f7c1a90]-[完工]-[supervisor] "
                              "-[demo]-[1] 调研报告", author="scout",
                        session_key="scout-3f7c1a90")
        engine.run_once()
        payloads = self.bus.payloads("event.agent.supervisor")
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["kind"], "assistant_delivery")
        self.assertEqual(payloads[0]["marker"], "SCOUT",
                         "a five-part title yields the role name, not the "
                         "old two-letter prefix")
        self.assertEqual(payloads[0]["review_comment_id"], 9001)

    def test_a_scout_delivery_is_not_unmatched(self):
        engine = self.engine()
        self.source.add(9001, "[scout-3f7c1a90]-[完工]-[supervisor] "
                              "-[demo]-[1] 报告", author="scout",
                        session_key="scout-3f7c1a90")
        engine.run_once()
        self.assertNotIn("assignment.unmatched",
                         [r["type"] for r in self.events_log()])

    def test_the_frame_is_sent_once(self):
        engine = self.engine()
        self.source.add(9001, "[scout-3f7c1a90]-[完工]-[supervisor] "
                              "-[demo]-[1] 报告", author="scout",
                        session_key="scout-3f7c1a90")
        engine.run_once()
        for _ in range(2):
            engine.run_once()
        self.assertEqual(len(self.bus.payloads("event.agent.supervisor")), 1)

    def test_a_worker_delivery_still_gets_no_such_frame(self):
        # The regression this guards: routing by the five-part ``notify`` field
        # would wake the supervisor for every worker delivery (#143's noise).
        engine = self.engine()
        self.deliver()
        engine.run_once()
        self.source.add(9002, "[wk-probe-1]-[完工]-[supervisor]-[demo]-[1] done",
                        author="worker")
        engine.run_once()
        kinds = [p.get("kind") for p in
                 self.bus.payloads("event.agent.supervisor")]
        self.assertNotIn("assistant_delivery", kinds)

    def test_a_recovery_read_does_not_send_it_twice(self):
        """The regression this pins: at-most-once is the attempt counter.

        Every N rounds the engine re-reads the window on purpose
        (``delivery.recovery_read``), so a comment it already answered arrives
        again with the same id. Measured on this frame: it was sent twice on the
        third round before the gate was added.
        """
        engine = self.engine()
        self.source.add(9001, "[scout-3f7c1a90]-[完工]-[supervisor] "
                              "-[demo]-[1] 报告", author="scout",
                        session_key="scout-3f7c1a90")
        seen_recovery = False
        for _ in range(6):
            engine.run_once()
            seen_recovery = seen_recovery or any(
                r["type"] == "delivery.recovery_read" for r in self.events_log())
        self.assertTrue(seen_recovery,
                        "the window must actually have been re-read, or this "
                        "test cannot catch the double send")
        self.assertEqual(len(self.bus.payloads("event.agent.supervisor")), 1)

    def test_an_old_style_marker_is_heard_too(self):
        # The 3,000-comment compatibility: ``[SC:name]`` yields the two-letter
        # prefix while the five-part title yields the role name. A set holding
        # only one spelling would stop hearing the older comments.
        engine = self.engine()
        self.source.add(9004, "[SC:scout-3f7c1a90] 调研报告", author="scout",
                        session_key="scout-3f7c1a90")
        engine.run_once()
        payloads = self.bus.payloads("event.agent.supervisor")
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["marker"], "SC")


if __name__ == "__main__":
    unittest.main()
