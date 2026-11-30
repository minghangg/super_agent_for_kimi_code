"""#169 返修回归：QA 退回的四条（P0×2／P1／P2×3），每条一个可复跑的判据。

Why a second file: the first delivery's tests could not catch either P0 - one
asserted the frame's *text* and the other only ever ran the inline path, so
"which table did the frame land in" was never asked. Each test below asks the
question the QA reproduction used, in the engine's own terms.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import pm_router
from super_agent.engine_parts import assistant_delivery, qa_streak
from tests.test_iss169_qa_notify import PASS, READY, THREAD
from tests.test_iss169_qa_notify import Base as Iss169Base


class AssistantFrameHasItsOwnLedger(Iss169Base):
    """P0-1: a long-lived report must never be retried as a PM verdict.

    The measured failure: the retry emitted ``kind=pm_verdict`` carrying 交付
    text, wrote ``release:<thread>:<delivery>`` with ``source="pm"``, and the
    real PM ``ready`` was then swallowed as "this release already rang".
    """

    SCOUT = ("[scout-3f7c1a90]-[完工]-[supervisor]-[demo]-[1] 报告")

    def scout_then_retry(self):
        engine = self.engine(mode="observe")
        self.deliver()
        self.source.add(9002, self.SCOUT, author="scout",
                        session_key="scout-3f7c1a90")
        engine.run_once()                  # dispatch suppressed
        engine.dispatch_enabled = True
        engine.run_once()                  # the retry pass runs here
        return engine

    def test_the_retry_sends_it_as_its_own_kind(self):
        self.scout_then_retry()
        frames = self.bus.payloads("event.agent.supervisor")
        self.assertEqual([p["kind"] for p in frames], ["assistant_delivery"],
                         "a re-send must not be relabelled a PM verdict")

    def test_the_retry_writes_no_release(self):
        engine = self.scout_then_retry()
        self.assertEqual(self.index(engine).get("release_frames") or {}, {},
                         "a report is not a release, and its retry never is")

    def test_the_real_pm_ready_still_rings(self):
        engine = self.scout_then_retry()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()
        self.source.add(9200, READY)
        engine.run_once()
        texts = self.bus.texts("event.agent.supervisor")
        self.assertTrue(any("【可关单】#1" in t for t in texts),
                        "the delivery text must not swallow the real release")
        self.assertEqual(len([t for t in texts if "【可关单】" in t]), 1)

    def test_the_tables_do_not_share_keys(self):
        engine = self.scout_then_retry()
        index = self.index(engine)
        self.assertTrue(index.get(assistant_delivery.TABLE),
                        "the frame is recorded in its own table")
        self.assertFalse(
            [k for k in (index.get("pm_frames") or {})
             if k.startswith("assistant_delivery:")],
            "and not in the PM table")

    def test_the_retry_is_at_most_once(self):
        engine = self.scout_then_retry()
        for _ in range(4):
            engine.run_once()
        kinds = [p["kind"] for p in self.bus.payloads("event.agent.supervisor")]
        self.assertEqual(kinds.count("assistant_delivery"), 1)


class EngineStaysUnderItsCeiling(Iss169Base):
    """P0-2: the ticket's ceiling is a repository assertion, not a preference."""

    def test_engine_py_is_at_or_below_4181(self):
        root = Path(__file__).resolve().parent.parent
        count = len((root / "super_agent" / "engine.py")
                    .read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(count, 4181, f"engine.py 长了：{count}")


class TheStreakHasAProductionEntryPoint(Iss169Base):
    """P1-3: a number the PM must read needs a command the PM can run."""

    def packet(self, assignment: str) -> dict:
        return {"requirement_id": "owner/demo#1", "requirement_ref": "issuecomment-1",
                "revision": 1, "requirement_hash": "sha256:" + "0" * 64,
                "approval_ref": "approval-1", "assignment": assignment,
                "review_policy": {"implementation_qa": True}}

    def write_index(self, tmp: str, streak: int) -> str:
        path = Path(tmp) / "index.json"
        path.write_text(json.dumps({"assignments": {"asg_1_worker_1": {
            "id": "asg_1_worker_1", "role": "worker",
            "review_readings": {str(10 + n): "reject" for n in range(streak)}}}}),
            encoding="utf-8")
        return str(path)

    def route(self, tmp: str, packet: Path, index: str):
        """Run the router and return ``(rc, route)``; stdout is its contract."""
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = pm_router.main(["--packet", str(packet),
                                 "--event", "implementation_qa",
                                 "--verdict", "reject", "--index", index])
        text = buf.getvalue().strip()
        return rc, (json.loads(text) if text.startswith("{") else {})

    def test_the_router_reads_the_streak_from_the_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "packet.json"
            packet.write_text(json.dumps(self.packet("asg_1_worker_1")),
                              encoding="utf-8")
            rc, route = self.route(tmp, packet, self.write_index(tmp, 2))
            self.assertEqual(rc, 0)
            self.assertEqual(route["action"], "escalate")

    def test_one_reject_in_the_index_still_dispatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "packet.json"
            packet.write_text(json.dumps(self.packet("asg_1_worker_1")),
                              encoding="utf-8")
            _rc, route = self.route(tmp, packet, self.write_index(tmp, 1))
            self.assertEqual(route["action"], "dispatch")

    def test_an_unreadable_index_says_so_and_routes_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = Path(tmp) / "packet.json"
            packet.write_text(json.dumps(self.packet("asg_1_worker_1")),
                              encoding="utf-8")
            bad = Path(tmp) / "index.json"
            bad.write_text("{not json", encoding="utf-8")
            rc, route = self.route(tmp, packet, str(bad))
            self.assertEqual(rc, 0, "a broken index is a warning, not a failure")
            self.assertEqual(route["action"], "dispatch",
                             "0 is the documented answer")

    def test_the_streak_lookup_is_used_by_production_code(self):
        # The defect was "function and test, no caller". This reads the source,
        # which is the only way to keep that from coming back silently.
        root = Path(__file__).resolve().parent.parent / "super_agent"
        callers = [p for p in root.rglob("*.py")
                   if "streak_for(" in p.read_text(encoding="utf-8")
                   and p.name != "qa_streak.py"]
        self.assertTrue(callers, "qa_streak.streak_for has no production caller")


class QaStreakSurvivesBadRecords(Iss169Base):
    """P2-3: the docstring promises "a bad record does not take the round down"."""

    def test_a_non_dict_assignment_answers_zero(self):
        for value in ("not a dict", [], 7, None):
            with self.subTest(value=value):
                self.assertEqual(qa_streak.qa_reject_streak(value), 0)
                self.assertEqual(qa_streak.qa_round(value), 0)

    def test_a_non_dict_index_answers_zero(self):
        self.assertEqual(qa_streak.streak_for("not a dict", "asg_1"), 0)

    def test_a_record_with_no_readings_answers_zero(self):
        self.assertEqual(qa_streak.qa_reject_streak({}), 0)
        self.assertEqual(qa_streak.qa_round({"review_readings": []}), 0)


class ARetryKeepsTheQaRound(Iss169Base):
    """P2-2: the stored verdict carries the round, so a re-send says the same."""

    def test_the_retry_resends_the_same_round_number(self):
        engine = self.engine(mode="observe")
        self.deliver()
        self.source.add(9100, PASS, author="qa", session_key="qa-demo-3f7c1a90")
        engine.run_once()                      # PM route suppressed
        index = self.index(engine)
        route_key = f"route:{THREAD}:9100"
        self.assertEqual(index["routes"][route_key]["qa_round"], 1,
                         "the round is stored with the verdict")
        engine.dispatch_enabled = True
        engine.run_once()                      # the retry re-sends it
        payloads = self.bus.payloads("event.agent.project_pm")
        self.assertEqual([p.get("qa_round") for p in payloads], [1])
        self.assertIn("第 1 次 QA", payloads[0]["text"])


class AnUnmarkedPassReachesAPerson(Iss169Base):
    """P2-1: ``consumers: ["doctor"]`` was a claim no doctor check honoured."""

    def test_the_row_lands_in_the_user_bucket(self):
        engine = self.engine()
        self.deliver()
        self.source.add(9100, "[QA] 通过（P0=0，可关单）", author="qa",
                        session_key="qa-demo-3f7c1a90")
        engine.run_once()
        index = self.index(engine)
        rows = [e for e in (index["issues"][THREAD].get("needs_person") or [])
                if str(e.get("reason") or "").startswith(
                    "route.supervisor_undeliverable")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "route.supervisor_undeliverable[user]")
        self.assertIn("fix_needed", rows[0]["detail"])

    def test_no_event_claims_a_consumer_that_does_not_read_it(self):
        root = Path(__file__).resolve().parent.parent / "super_agent"
        hits = [p for p in root.rglob("*.py")
                if "review.unmarked" in p.read_text(encoding="utf-8")]
        self.assertEqual(hits, [], "the event type was removed with the claim")


if __name__ == "__main__":
    unittest.main()
