"""P4-7 后续队列: the PM verdict and its frame are modules over explicit contexts.

What these cases pin is the **seam** the move created:

* every function here reads only the context it is handed - a stub with the
  same fields drives it, so nothing reaches back into the engine;
* the engine keeps one forwarder per public entry point, so the call surface
  the suite already uses did not change;
* the seams are resolved at call time, so an instance-level override (a test
  patching ``engine._release_announced``) is still what runs.

The behaviour itself - which state rings, which is silent, what a person reads -
is pinned end to end by ``test_engine_pm_route``, ``test_supervisor_route`` and
``test_iss169_qa_notify``. These cases pin the module boundary, and the three
outcomes ``settle_frame`` exists to keep apart.

Run: ``python -m pytest tests/test_p4_7_pm_verdict.py -q``
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import at_ledger as at_ledger_mod
from super_agent.engine_parts import pm_frames as pf
from super_agent.engine_parts import pm_verdict as pv

THREAD = "owner/demo#1"
NOW = "2026-12-09T00:00:00+00:00"


class _Store:
    def __init__(self, attempted=0):
        self.events = []
        self.attempted = attempted

    def log_event(self, row):
        self.events.append(row)

    def action_attempted(self, action_id):
        return self.attempted

    def types(self):
        return [row.get("type") for row in self.events]


def _verdict_ctx(store, **overrides):
    ctx = pv.PmContext(
        store=store, cfg={}, now=lambda: NOW,
        at_mode=lambda issue: False,
        pm_verified=lambda thread, comment: True,
        escalation_marker=lambda body, first_line_only=True: "",
        escalation_from_supervisor=lambda index, comment: False,
        pm_needs_person=lambda index, thread, cid, reason, detail,
        verdict=None: None,
        record_verdict=lambda index, thread, verdict, cid: {
            "thread": thread, "comment_id": cid,
            "state": verdict.get("state") or "", "matched": ""},
        route_pm_frame=lambda index, thread, issue, comment, verdict, **kw: {
            "dispatched": True, "ok": True},
        note_undeliverable=lambda *a, **k: None,
        mark_release=lambda index, thread, cid, **kw: index.setdefault(
            "release_frames", {}).setdefault("release:marked", {}),
        release_announced=lambda index, thread, cid, declared=None: None,
        requirement_event_error=lambda *a, **k: "")
    for key, value in overrides.items():
        object.__setattr__(ctx, key, value)
    return ctx


def _frame_ctx(store, **overrides):
    ctx = pf.PmFrameContext(
        store=store, cfg={"engine": {"pm_stall_rounds": 2}}, now=lambda: NOW,
        supervisor_sid=lambda index=None: "session_sup",
        route_action=lambda thread, issue, cid, payload, event, **kw: {
            "kind": "bus_inject", "event": event},
        dispatch=lambda action, **kw: {"dispatched": True, "ok": True},
        note_undeliverable=lambda *a, **k: None,
        clear_route_refusal=lambda record: None,
        count_route_refusal=lambda *a, **k: None,
        issue_state=lambda issue: "open",
        pm_answered=lambda index, thread: False,
        pm_pending=lambda: set(),
        fire_stall=lambda *a, **k: {})
    for key, value in overrides.items():
        object.__setattr__(ctx, key, value)
    return ctx


class TheContextIsTheWholeInput(unittest.TestCase):
    def test_a_working_verdict_is_silent_and_commits_the_ledger(self):
        store = _Store()
        index = {}
        state, reason = pv.on_pm_verdict(
            _verdict_ctx(store), index, THREAD, 1,
            {"id": 10, "body": "[PM] 修复中 #1"},
            {"state": "working", "issue": 1})
        self.assertEqual((state, reason), ("pm_verdict", ""))
        self.assertIn("pm.verdict", store.types())

    def test_a_ready_verdict_goes_through_the_frame_seam(self):
        calls = []

        def route(index, thread, issue, comment, verdict, **kw):
            calls.append(kw)
            return {"dispatched": True, "ok": True}

        index = {}
        pv.on_pm_verdict(
            _verdict_ctx(_Store(), route_pm_frame=route), index, THREAD, 1,
            {"id": 10, "body": "[PM] 可关单 #1"}, {"state": "ready", "issue": 1})
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0]["exception"])
        self.assertIn("release:marked", index.get("release_frames") or {})

    def test_an_unverified_verdict_is_a_person_row_and_no_frame(self):
        store = _Store()
        rows = []
        ctx = _verdict_ctx(
            store, pm_verified=lambda thread, comment: False,
            pm_needs_person=lambda index, thread, cid, reason, detail,
            verdict=None: rows.append(reason))
        state, _ = pv.on_pm_verdict(
            ctx, {}, THREAD, 1, {"id": 10, "body": "[PM] 可关单 #1"},
            {"state": "ready", "issue": 1})
        self.assertEqual(state, "needs_person")
        self.assertEqual(rows, ["pm.verdict_unverified[user]"])
        self.assertEqual(store.types(), ["pm.unverified"])

    def test_a_self_authored_escalation_is_tracked_and_never_routed(self):
        store = _Store()
        routed = []
        ctx = _verdict_ctx(
            store,
            escalation_marker=lambda body, first_line_only=True: "[decision]",
            escalation_from_supervisor=lambda index, comment: True,
            route_pm_frame=lambda *a, **k: routed.append(a) or {})
        state, reason = pv.on_pm_verdict(
            ctx, {}, THREAD, 1, {"id": 10, "body": "[decision] ..."},
            {"state": "", "issue": 1})
        self.assertEqual(state, "tracked")
        self.assertIn("supervisor", reason)
        self.assertEqual(routed, [])
        self.assertEqual(store.types(), ["pm.escalation", "pm.escalation_self"])

    def test_a_wrong_issue_verdict_is_refused_before_the_ledger(self):
        store = _Store()
        ctx = _verdict_ctx(store)
        state, reason = pv.on_pm_verdict(
            ctx, {}, THREAD, 1, {"id": 10, "body": "[PM] 可关单 #2"},
            {"state": "ready", "issue": 2})
        self.assertEqual(state, "needs_person")
        self.assertIn("#2", reason)
        self.assertIn("pm.verdict_wrong_issue", store.types())


class SettleFrameKeepsThreeOutcomesApart(unittest.TestCase):
    def test_a_confirmed_release_writes_the_ledger(self):
        written = []
        ctx = _verdict_ctx(
            _Store(), mark_release=lambda index, thread, cid, **kw:
            written.append(kw) or {})
        state, _ = pv.settle_frame(
            ctx, {}, THREAD, 1, 10, {"dispatched": True, "ok": True},
            exception=False, reason="", verdict={"delivery": 9}, state="ready")
        self.assertEqual(state, "pm_verdict")
        self.assertEqual(written[0]["source"], "pm")

    def test_an_unconfirmed_send_leaves_a_row_and_no_ledger(self):
        written, noted = [], []
        ctx = _verdict_ctx(
            _Store(),
            mark_release=lambda *a, **k: written.append(a),
            note_undeliverable=lambda index, thread, cid, detail, **k:
            noted.append(detail))
        pv.settle_frame(
            ctx, {}, THREAD, 1, 10, {"dispatched": True, "ok": False},
            exception=False, reason="", verdict=None, state="ready")
        self.assertEqual(written, [])
        self.assertEqual(len(noted), 1)
        self.assertIn("not confirmed", noted[0])

    def test_an_exception_that_never_left_is_a_person_row(self):
        rows = []
        ctx = _verdict_ctx(
            _Store(),
            pm_needs_person=lambda index, thread, cid, reason, detail,
            verdict=None: rows.append(reason))
        state, _ = pv.settle_frame(
            ctx, {}, THREAD, 1, 10, {"dispatched": False, "reason": "no sid"},
            exception=True, reason="pm reports blocked", verdict=None,
            state="blocked")
        self.assertEqual(state, "needs_person")
        self.assertEqual(rows, ["pm.verdict[user]"])

    def test_a_quiet_undispatched_release_is_left_to_the_retry(self):
        rows = []
        ctx = _verdict_ctx(
            _Store(),
            pm_needs_person=lambda *a, **k: rows.append(a))
        state, reason = pv.settle_frame(
            ctx, {}, THREAD, 1, 10, {"dispatched": False, "reason": "later"},
            exception=False, reason="", verdict=None, state="ready")
        self.assertEqual((state, reason), ("pm_verdict", ""))
        self.assertEqual(rows, [])


class TheReleaseLedgerIsOneTable(unittest.TestCase):
    def test_the_key_is_the_delivery_the_comment_judges(self):
        key = at_ledger_mod.release_key(
            {}, THREAD, 9100, delivery_for=lambda i, t, c, d: 9001)
        self.assertEqual(key, f"release:{THREAD}:9001")

    def test_announced_reads_what_mark_release_wrote(self):
        index = {}
        delivery_for = lambda i, t, c, d: 9001
        at_ledger_mod.mark_release(
            index, THREAD, 9100, source="pm", comment_id=9100,
            delivery_for=delivery_for, now=NOW)
        row = at_ledger_mod.release_announced(
            index, THREAD, 9100, delivery_for=delivery_for)
        self.assertEqual(row["source"], "pm")

    def test_an_at_frame_key_never_reads_as_a_release(self):
        index = {}
        at_ledger_mod.mark_frame(index, THREAD, 9100, kind="at_ready", now=NOW)
        self.assertIsNone(at_ledger_mod.release_announced(
            index, THREAD, 9100, delivery_for=lambda i, t, c, d: 9100))


class TheStallAlarmReadsTwoSources(unittest.TestCase):
    def test_the_signed_ledger_answers_before_the_rows(self):
        index = {"pm_verdicts": {THREAD: {"state": "ready"}}}
        self.assertTrue(pf.pm_answered(_frame_ctx(_Store()), index, THREAD))

    def test_a_pending_verdict_in_the_batch_counts_too(self):
        ctx = _frame_ctx(_Store(), pm_pending=lambda: {THREAD})
        self.assertTrue(pf.pm_answered(ctx, {}, THREAD))

    def test_one_round_counts_once_and_the_hold_fires_once(self):
        fired = []
        ctx = _frame_ctx(
            _Store(),
            pm_answered=lambda index, thread: False,
            fire_stall=lambda *a, **k: fired.append(k) or {})
        index = {"assignments": {"a": {
            "id": "a", "thread": THREAD, "issue": 1, "role": "worker",
            "status": "waiting_release", "qa_verdict": "pass",
            "delivery_comment_id": 9001}}}
        self.assertEqual(pf.check_pm_stall(ctx, index), 0)
        self.assertEqual(pf.check_pm_stall(ctx, index), 1)
        self.assertEqual(pf.check_pm_stall(ctx, index), 0)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["kind"], "pm")


class TheRetryIsAFirstDelivery(unittest.TestCase):
    def test_a_retry_settles_through_the_ledger_seam(self):
        settled = []

        def settle(index, thread, issue, cid, result, **kw):
            settled.append((cid, kw["key"]))
            return "pm_verdict", ""

        index = {"pm_frames": {"pm:1": {
            "thread": THREAD, "comment_id": 10, "issue": 1,
            "exception": False, "text": "t", "delivery": 9001}}}
        sent = pf.retry_pm_frames(_frame_ctx(_Store()), index, settle=settle)
        self.assertEqual(sent, 1)
        self.assertEqual(settled, [(10, "pm:1")])


if __name__ == "__main__":
    unittest.main()
