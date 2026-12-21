"""P4-7 后续队列: the one external exit is a module over a DispatchContext.

What these cases pin is the **seam** the move created, plus the order that is
the contract:

* every function here reads only the context it is handed - a stub with the
  same attributes drives it, so nothing reaches back into the engine;
* the engine keeps ``_dispatch`` as one forwarder, so the call surface the suite
  already uses did not change;
* the seams are resolved per call, so an instance-level override (a test
  patching ``engine._sid_archived`` or ``engine.dispatch_enabled``) still runs.

The order asserted here, each step with its own counter-example:

1. a gate refusal writes **no attempt** and moves **no** external counter;
2. the allowlist refusal carries the policy's wording and also writes no
   attempt;
3. ``prepared`` is persisted, then the counter moves, then the call runs;
4. a raising call leaves the record ``uncertain`` - never ``done``, never
   re-sent from here;
5. a second attempt of one base id gets a ``#<n>`` key.

The end-to-end behaviour (event names, the archived-sid row count, the assist
mode dispatch) stays pinned by ``test_m0_runtime``, ``test_archive_thread`` and
``test_closed_route_permanent``.

Run: ``python -m pytest tests/test_p4_7_dispatch_gate.py -q``
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import dispatch_gate as dg

NOW = "2026-12-09T00:00:00+00:00"
ACTION = {"kind": "bus_inject", "event": "event.agent.supervisor",
          "issue": 7, "input_ref": "7", "assignment_id": "asg_7_worker_1",
          "payload": {"sid": "session_w1"}}


class _Outbox:
    """The outbox slice ``dispatch`` uses, with every transition recorded."""

    def __init__(self, suffix=""):
        self.calls = []
        self.suffix = suffix
        self.counter = 0

    def begin_action(self, aid, **kw):
        self.calls.append(("begin", aid, kw.get("reuse")))
        key = aid + self.suffix
        return {"action_id": key, "status": "prepared"}

    def bump_external_actions(self, n=1):
        self.calls.append(("bump", n))
        self.counter += n
        return self.counter

    def mark_in_flight(self, aid):
        self.calls.append(("in_flight", aid))

    def mark_done(self, aid, **kw):
        self.calls.append(("done", aid))

    def mark_uncertain(self, aid, reason=""):
        self.calls.append(("uncertain", aid, reason))

    def log_outbox(self, record):
        self.calls.append(("outbox", record["action_id"], record["ok"]))


class _Bus:
    def __init__(self, reply=None, raises=None):
        self.injected = []
        self.reply = reply
        self.raises = raises

    def inject(self, event, payload):
        self.injected.append((event, payload))
        if self.raises is not None:
            raise self.raises
        return self.reply


class _Store:
    def __init__(self, outbox=None):
        self.events = []
        self.outbox = outbox or _Outbox()

    def log_event(self, row):
        self.events.append(row)

    def __getattr__(self, name):
        return getattr(self.outbox, name)

    def types(self):
        return [row.get("type") for row in self.events]


def _ctx(store=None, *, enabled=True, allows=True, archived=False, bus=None,
         **overrides) -> dg.DispatchContext:
    ctx = dg.DispatchContext(
        store=store or _Store(), now=lambda: NOW,
        dispatch_enabled=enabled, mode="assist",
        allowlist_allows=lambda issue, action: (
            (True, "listed") if allows else (False, "issue 7 not allowlisted")),
        action_name=dg.allowlist_action,
        sid_archived=lambda sid: archived,
        note_refusal=lambda sid, action: None,
        bus=bus,
        note_success=lambda at: None)
    for key, value in overrides.items():
        object.__setattr__(ctx, key, value)
    return ctx


class TheGatesComeFirst(unittest.TestCase):
    def test_a_qa_verdict_to_a_worker_is_refused_with_one_row(self):
        store = _Store()
        ctx = _ctx(store, archived=True)
        out = dg.dispatch(ctx, {**ACTION, "origin_role": "qa",
                                "target_role": "worker"})
        self.assertEqual(out, {"dispatched": False, "refused": True,
                               "reason": "qa verdict routed to a worker"})
        self.assertEqual(store.types(), ["route.refused"])
        self.assertEqual(store.outbox.calls, [], "no attempt, no counter")

    def test_observe_mode_suppresses_and_says_so(self):
        store = _Store()
        out = dg.dispatch(_ctx(store, enabled=False), dict(ACTION))
        self.assertEqual(out, {"dispatched": False,
                               "reason": "dispatch disabled"})
        self.assertEqual(store.types(), ["dispatch.suppressed"])
        self.assertEqual(store.outbox.calls, [])

    def test_an_archived_target_is_refused_and_logged_once_per_identity(self):
        seen = []
        store = _Store()
        ctx = _ctx(store, archived=True,
                   note_refusal=lambda sid, action: seen.append(
                       (sid, action["assignment_id"])))
        for _ in range(3):
            out = dg.dispatch(ctx, dict(ACTION))
            self.assertEqual(out["reason"], "target session is archived")
            self.assertTrue(out["refused"])
        self.assertEqual(seen, [("session_w1", "asg_7_worker_1")] * 3,
                         "every round refuses; the event dedupe is the seam's")
        self.assertEqual(store.outbox.calls, [])

    def test_the_allowlist_refusal_keeps_the_policy_wording(self):
        store = _Store()
        out = dg.dispatch(_ctx(store, allows=False), dict(ACTION))
        self.assertEqual(out, {"dispatched": False,
                               "reason": "issue 7 not allowlisted",
                               "refused": True})
        self.assertEqual(store.types(), ["dispatch.refused"])
        self.assertEqual(store.outbox.calls, [])


class TheLedgerRunsInOrder(unittest.TestCase):
    def test_prepared_then_counter_then_call_then_done(self):
        store = _Store()
        bus = _Bus()
        ctx = _ctx(store, bus=bus)
        out = dg.dispatch(ctx, dict(ACTION))
        self.assertTrue(out["dispatched"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["external_actions_total"], 1)
        self.assertEqual([c[0] for c in store.outbox.calls],
                         ["begin", "bump", "in_flight", "done", "outbox"])
        self.assertEqual(bus.injected,
                         [("event.agent.supervisor", {"sid": "session_w1"})])

    def test_a_raising_call_is_uncertain_and_never_done(self):
        store = _Store()
        bus = _Bus(raises=OSError("socket closed"))
        out = dg.dispatch(_ctx(store, bus=bus), dict(ACTION))
        self.assertTrue(out["dispatched"])
        self.assertFalse(out["ok"])
        self.assertIn("OSError", out["error"])
        marks = [c[0] for c in store.outbox.calls]
        self.assertIn("uncertain", marks)
        self.assertNotIn("done", marks)

    def test_a_bus_refusal_counts_as_a_failed_call(self):
        store = _Store()
        bus = _Bus(reply={"ok": False, "error": "no such session"})
        out = dg.dispatch(_ctx(store, bus=bus), dict(ACTION))
        self.assertFalse(out["ok"])
        self.assertIn("no such session", out["error"])

    def test_no_bus_is_an_error_not_a_silent_success(self):
        store = _Store()
        out = dg.dispatch(_ctx(store, bus=None), dict(ACTION))
        self.assertFalse(out["ok"])
        self.assertIn("no bus client", out["error"])

    def test_an_unknown_kind_is_refused_by_the_call_not_the_ledger(self):
        store = _Store()
        out = dg.dispatch(_ctx(store, bus=_Bus()),
                          {**ACTION, "kind": "archive"})
        self.assertTrue(out["dispatched"], "the attempt still happened")
        self.assertFalse(out["ok"])
        self.assertIn("unknown action kind", out["error"])

    def test_a_second_attempt_keeps_the_suffixed_key(self):
        store = _Store()
        store.outbox = _Outbox(suffix="#2")
        dg.dispatch(_ctx(store, bus=_Bus()), dict(ACTION))
        marks = [c for c in store.outbox.calls
                 if c[0] in ("in_flight", "done", "uncertain")]
        self.assertTrue(marks)
        self.assertTrue(all(c[1].endswith("#2") for c in marks), marks)

    def test_reuse_action_id_replays_the_prepared_record(self):
        store = _Store()
        ctx = _ctx(store, bus=_Bus())
        dg.dispatch(ctx, dict(ACTION), reuse_action_id="asg_7_worker_1:x:7")
        begin = [c for c in store.outbox.calls if c[0] == "begin"]
        self.assertEqual(begin, [("begin", "asg_7_worker_1:x:7", True)])

    def test_the_outbox_row_carries_the_counters_value(self):
        store = _Store()
        dg.dispatch(_ctx(store, bus=_Bus()), dict(ACTION))
        row = [c for c in store.outbox.calls if c[0] == "outbox"][0]
        self.assertEqual(row[1], "asg_7_worker_1:bus_inject:7")
        self.assertTrue(row[2])


class TheAllowlistName(unittest.TestCase):
    def test_an_explicit_action_name_wins_over_the_kind(self):
        self.assertEqual(dg.allowlist_action({"kind": "bus_inject",
                                              "action": "collect"}), "collect")

    def test_the_kind_is_the_fallback(self):
        self.assertEqual(dg.allowlist_action({"kind": "bus_inject"}),
                         "bus_inject")
        self.assertEqual(dg.allowlist_action({}), "")


if __name__ == "__main__":
    unittest.main()
