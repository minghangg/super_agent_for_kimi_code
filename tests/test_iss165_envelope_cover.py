"""#165: a supervisor's own ``退回``/``收口`` must reach the PM, and gaps shout once.

The defect this file pins: ``envelope.legacy_map`` reused ``markers.parse_review``
to decide what a comment is, and that parser requires a QA session key - correctly,
because ``完工`` is also every worker's "I finished". So a **supervisor's**
``退回`` fell through to ``type=""`` plus ``unknown_marker``, no wake frame was
built, and the PM learned about the return only if it happened to poll.

Six properties, mapped to the ticket's hard criteria:

1. supervisor ``退回`` is no longer unknown ................... ``test_supervisor_reject``
2. supervisor ``收口``/``派单`` likewise ..................... ``test_supervisor_close``
3. the QA guard is **not** loosened .......................... ``test_the_qa_guard``
4. a QA ``退回`` still reads ``reject`` ...................... ``test_a_qa_reject``
5. the supervisor's return wakes the PM ...................... ``test_the_return_wakes``
6. an unknown shouts by coverage, not by count ............... ``TestCoverage``

The last one is the user's own correction: "连续 N 条" was rejected because the
84 ``envelope.unknown`` rows on the live deployment were almost all ordinary
dispatches, so a count-based rule fires on the healthy path.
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

from super_agent import envelope, envelope_actions, envelope_unknown, markers
from super_agent.engine_parts import supervisor_signal

REPO = "owner/lwa"
KEY = f"{REPO}#155"
SUPERVISOR = "supervisor-6186a44d"
PM = "pm-lwa-20261201-35075c92"
QA = "qa-lwa-ISS-155"
WORKER = "wk-165-envelope-20261201-cd767c"


def line(who: str, action: str, notify: str = "pm-lwa") -> str:
    return f"[{who}]-[{action}]-[{notify}]-[lwa]-[7261051243] # x"


class SupervisorVerdicts(unittest.TestCase):
    """Criteria 1 and 2: the three supervisor actions each get a type."""

    def _map(self, who: str, action: str) -> dict:
        return envelope.legacy_map(line(who, action), repo=REPO, issue=155,
                                   cid=7261087437)

    def test_supervisor_reject_is_no_longer_unknown(self):
        env = self._map(SUPERVISOR, "退回")
        self.assertEqual(env["type"], "supervisor_reject")
        self.assertNotIn("unknown_marker", env)

    def test_supervisor_close_and_dispatch_are_typed(self):
        self.assertEqual(self._map(SUPERVISOR, "收口")["type"], "supervisor_close")
        self.assertEqual(self._map(SUPERVISOR, "派单")["type"],
                         "supervisor_dispatch")

    def test_the_pm_dispatch_is_typed_too(self):
        self.assertEqual(self._map(PM, "派单")["type"], "pm_dispatch")

    def test_a_supervisor_verdict_still_reads_as_a_verdict(self):
        # ``裁决``/``告警`` were already handled by ``parse_pm_verdict``; the
        # fork must not change the answer they had.
        self.assertEqual(self._map(SUPERVISOR, "裁决")["type"], "pm_verdict")
        self.assertEqual(self._map(SUPERVISOR, "告警")["type"], "pm_verdict")

    def test_a_receipt_needs_no_envelope(self):
        env = self._map(SUPERVISOR, "接单")
        self.assertEqual(env["type"], "")
        self.assertEqual(env["declared_kind"], envelope_actions.NOT_NEEDED)
        self.assertNotIn("unknown_marker", env)


class TheQaGuardIsUntouched(unittest.TestCase):
    """Criteria 3 and 4 - the rule #165 explicitly forbids loosening."""

    def test_the_qa_guard_still_refuses_a_worker_完工(self):
        self.assertIsNone(markers.parse_review(line(WORKER, "完工")))
        self.assertIsNone(markers.parse_delivery(line(QA, "完工")))

    def test_a_qa_reject_still_reads_reject(self):
        review = markers.parse_review(line(QA, "退回"))
        self.assertIsNotNone(review)
        self.assertEqual(review["verdict"], "reject")

    def test_a_worker_verdict_is_not_a_pass(self):
        # The forgery the guard exists for: a worker typing one word.
        self.assertIsNone(markers.parse_review(line(WORKER, "完工")))
        self.assertIsNone(markers.parse_review(line(WORKER, "裁决")))

    def test_a_worker_verdict_gets_no_envelope_type(self):
        env = envelope.legacy_map(line(WORKER, "裁决"), repo=REPO, issue=155,
                                  cid=1)
        self.assertEqual(env["type"], "")
        self.assertEqual(env["declared_kind"], envelope_actions.FORBIDDEN)


class Coverage(unittest.TestCase):
    """Criterion 6a: the 12×4 table has no unknown cell."""

    def test_every_cell_answers_something(self):
        for row in envelope_actions.coverage():
            with self.subTest(action=row["action"], role=row["role"]):
                self.assertNotEqual(row["cell"], "?", "覆盖表不许留未知格")
                self.assertTrue(row["cell"] in envelope_actions._KINDS or row["type"])

    def test_the_table_covers_all_twelve_actions_and_four_roles(self):
        self.assertEqual(len(envelope_actions.coverage()), 12 * 4)
        self.assertEqual(set(envelope_actions.ACTIONS),
                         set(markers.NOTIFY_ACTIONS))

    def test_the_cli_prints_the_table_without_a_question_mark(self):
        text = envelope_actions.coverage_text()
        self.assertNotIn("?", text)
        for action in envelope_actions.ACTIONS:
            self.assertIn(action, text)

    def test_the_module_entry_point_exits_zero(self):
        # ``python -m super_agent.envelope_actions --coverage`` is the command
        # #165 names. ``envelope.main`` was dropped: a new pure function may not
        # land in a file already over the target, even as a one-line forwarder.
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(envelope_actions.main(["--coverage"]), 0)
        self.assertIn("supervisor_reject", buf.getvalue())


class WhoShouts(unittest.TestCase):
    """Criterion 6b-6d: quiet where the design says so, one line per defect."""

    def test_a_dispatch_does_not_shout(self):
        # 6b: the 84 live unknown rows were almost all dispatches. A dispatch now
        # carries ``pm_dispatch``/``supervisor_dispatch`` (or ``not_needed``), so
        # the envelope is built and nothing reaches the mismatch log.
        for who, kind in ((PM, "pm_dispatch"),
                          (SUPERVISOR, "supervisor_dispatch")):
            with self.subTest(who=who):
                self.assertFalse(envelope_unknown.is_loud(who, "派单", kind))
                self.assertEqual(envelope_unknown.expected_type(who, "派单"), kind)
        for who in (QA, WORKER):
            with self.subTest(who=who):
                self.assertEqual(envelope_unknown.expected_type(who, "派单"), "")

    def test_a_receipt_does_not_shout(self):
        self.assertFalse(envelope_unknown.is_loud(WORKER, "接单", ""))

    def test_a_declared_type_that_did_not_arrive_shouts(self):
        # 6c: before the fix this was the supervisor's ``退回``.
        self.assertTrue(envelope_unknown.is_loud(SUPERVISOR, "退回", ""))

    def test_a_forbidden_action_shouts(self):
        self.assertTrue(envelope_unknown.is_loud(WORKER, "裁决", ""))

    def test_a_built_envelope_never_shouts(self):
        self.assertFalse(envelope_unknown.is_loud(SUPERVISOR, "退回",
                                                  "supervisor_reject"))

    def test_the_dedup_key_is_action_plus_role(self):
        self.assertEqual(envelope_unknown.row(
            at="2026-12-01T00:00:00+00:00", repo=REPO, issue=155, cid=1,
            who=WORKER, action="裁决")["dedup"], "裁决|worker")


class TheLogAndTheCounter(unittest.TestCase):
    """Criteria 6d and 6e: one line per defect, and a number the page can show."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "envelope_unknown.log"

    def _row(self, who: str = WORKER, action: str = "裁决") -> dict:
        return envelope_unknown.row(
            at="2026-12-01T00:00:00+00:00", repo=REPO, issue=155, cid=1,
            who=who, action=action)

    def test_the_first_defect_is_written(self):
        row = self._row()
        self.assertTrue(envelope_unknown.should_record(self.log, row))
        self.assertEqual(envelope_unknown.append(self.log, row), "")
        self.assertEqual(len(envelope_unknown.today_rows(self.log)), 1)

    def test_the_same_defect_is_written_once(self):
        # 6d: three identical comments ⇒ one line.
        for _ in range(3):
            row = self._row()
            if envelope_unknown.should_record(self.log, row):
                envelope_unknown.append(self.log, row)
        self.assertEqual(len(envelope_unknown.today_rows(self.log)), 1)

    def test_a_different_defect_gets_its_own_line(self):
        # ``裁决`` is forbidden for a worker and ``退回`` too; two different
        # defects, so two lines - the dedup window is per ``do + role``.
        for action in ("裁决", "退回"):
            row = self._row(action=action)
            if envelope_unknown.should_record(self.log, row):
                envelope_unknown.append(self.log, row)
        self.assertEqual(len(envelope_unknown.today_rows(self.log)), 2)

    def test_today_counts_only_this_day(self):
        self.assertEqual(envelope_unknown.append(self.log, self._row()), "")
        self.assertEqual(envelope_unknown.append(
            self.log, {**self._row(action="收口", ),
                       "at": "2026-11-30T00:00:00+00:00"}), "")
        self.assertEqual(envelope_unknown.count_today(self.log, "2026-12-01"), 1)

    def test_an_absent_log_counts_zero_and_an_unreadable_one_does_not(self):
        self.assertEqual(envelope_unknown.count_today(self.log, "2026-12-01"), 0)
        # A directory where a file is expected: ``OSError``, not 「没有缺口」.
        blocked = self.root / "blocked"
        blocked.mkdir()
        self.assertIsNone(envelope_unknown.count_today(blocked, "2026-12-01"))


class FrontPage(unittest.TestCase):
    """Criterion 6e: ``stats.envelope_mismatch > 0`` shows up on the page."""

    def test_a_missing_key_reads_unknown_not_zero(self):
        value, problem = envelope_unknown.untrusted_value({"stats": {}})
        self.assertIsNone(value)
        self.assertTrue(problem)

    def test_the_strip_prints_the_number(self):
        from super_agent import workbench_ui_envelope as strip
        self.assertEqual(strip.value({"envelope_mismatch_today": 3}), "3")
        self.assertEqual(strip.value({"envelope_mismatch_today": None}), "UNKNOWN")
        self.assertIn("3", strip.note({"envelope_mismatch_today": 3,
                                       "envelope_mismatch_red": True}))

    def test_the_view_reads_the_state_file(self):
        from super_agent import workbench_ui_delivery
        tmp = tempfile.TemporaryDirectory(prefix="iss165p_")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = root / "delivery_watch_state.json"
        state.write_text(json.dumps({
            "stats": {"date": "2026-12-01", "envelope_mismatch": 2},
            "pending": {}, "baseline_established": True}), encoding="utf-8")
        with mock.patch.object(workbench_ui_delivery, "state_path",
                               return_value=state):
            view = workbench_ui_delivery.alert(root, {}, root / "agent.json")
        self.assertEqual(view["envelope_mismatch_today"], 2)
        self.assertTrue(view["envelope_mismatch_red"])


class StubEngine:
    """The two facts ``supervisor_signal`` reads off a host, and nothing else."""

    def __init__(self, root: Path):
        self.events = []
        self.frames = []
        self.root = root
        self.store = mock.Mock()
        self.store.root = root
        self.store.log_event = self.events.append

    def _route_pm_frame(self, index, thread, issue, comment, verdict, *,
                        exception, reason="", action_key="", body_text=""):
        self.frames.append({"thread": thread, "cid": comment.get("id"),
                            "kind": verdict.get("signal"), "reason": reason,
                            "exception": exception, "text": body_text,
                            "action_key": action_key})
        return {"dispatched": True, "ok": True, "reason": ""}


class TheReturnWakesThePM(unittest.TestCase):
    """Criterion 5: the event stream carries a frame, not just ``comment.processed``."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165w_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = StubEngine(self.root)
        self.index = {}
        self.comment = {"id": 7261087437, "body": line(SUPERVISOR, "退回")}

    def test_the_supervisor_reject_sends_one_frame(self):
        env = envelope.legacy_map(self.comment["body"], repo=REPO, issue=155,
                                  cid=7261087437)
        state = supervisor_signal.wake(self.engine, self.index, KEY, 155,
                                       self.comment, env)
        self.assertEqual(state, "tracked")
        self.assertEqual(len(self.engine.frames), 1)
        frame = self.engine.frames[0]
        self.assertEqual(frame["kind"], "supervisor_reject")
        self.assertTrue(frame["exception"])
        self.assertIn("退回", frame["text"])
        self.assertEqual([e["type"] for e in self.engine.events],
                         ["route.supervisor_signal"])

    def test_a_receipt_sends_nothing(self):
        env = envelope.legacy_map(line(SUPERVISOR, "接单"), repo=REPO, issue=155,
                                  cid=1)
        self.assertEqual(supervisor_signal.wake(self.engine, self.index, KEY,
                                                155, self.comment, env), "")
        self.assertEqual(self.engine.frames, [])

    def test_a_dispatch_sends_nothing(self):
        # The message storm: a dispatch is carried by its comment and the
        # receipt sentinel, so waking the PM for it is exactly the noise the
        # user rejected.
        for who, action in ((PM, "派单"), (SUPERVISOR, "派单")):
            env = envelope.legacy_map(line(who, action), repo=REPO, issue=155,
                                      cid=1)
            supervisor_signal.wake(self.engine, self.index, KEY, 155,
                                   self.comment, env)
        self.assertEqual(self.engine.frames, [])

    def test_a_delivery_and_a_review_are_not_woken_twice(self):
        # Measured regression: including ``delivery``/``review`` here produced a
        # second payload for one AT question (``test_engine_at_verdict``).
        for who, action in ((WORKER, "完工"), (QA, "退回")):
            env = envelope.legacy_map(line(who, action), repo=REPO, issue=155,
                                      cid=1)
            self.assertEqual(supervisor_signal.signal(env), "")

    def test_a_mismatch_writes_one_log_line_and_one_event(self):
        env = envelope.legacy_map(line(WORKER, "裁决"), repo=REPO, issue=155,
                                  cid=2)
        comment = {"id": 2, "body": line(WORKER, "裁决")}
        supervisor_signal.record_mismatch(self.engine, env, KEY, comment, "logged")
        supervisor_signal.record_mismatch(self.engine, env, KEY, comment, "logged")
        rows = envelope_unknown.today_rows(
            self.engine.store.root / envelope_unknown.LOG_NAME)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["who_role"], "worker")
        self.assertEqual(rows[0]["do"], "裁决")

    def test_a_receipt_writes_no_mismatch_row(self):
        env = envelope.legacy_map(line(WORKER, "接单"), repo=REPO, issue=155,
                                  cid=3)
        supervisor_signal.record_mismatch(
            self.engine, env, KEY, {"id": 3, "body": line(WORKER, "接单")},
            "logged")
        self.assertEqual(envelope_unknown.today_rows(
            self.engine.store.root / envelope_unknown.LOG_NAME), [])


if __name__ == "__main__":
    unittest.main()
