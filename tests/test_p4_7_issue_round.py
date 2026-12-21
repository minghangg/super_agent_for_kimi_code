"""P4-7 后续队列: one issue's round is a module over an IssueContext.

The chain (flow gate -> read -> requirement gate -> assignment sync -> triage ->
cursor) used to be four private methods of ``Engine``, each calling the next.
What these cases pin is the **seam** that move created, plus the two invariants
a refactor of this chain can break silently:

* every function here reads only the context it is handed - a stub with the
  same attributes drives it, so nothing reaches back into the engine;
* the engine keeps one forwarder per public entry point, so the call surface
  the suite already uses did not change;
* the seams are resolved at call time, so an instance-level override (a test
  patching ``engine._sync_assignments``) is still what runs;
* **the cursor moves only over consumed comments** - a paused read, a refused
  batch and a stopped flow all leave the position byte for byte.

Event names and ``needs_person`` reasons are pinned by ``test_iss130_batch_round``
and ``test_iss128_history_complete``; these cases pin the seam, not the wording.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from super_agent.engine_parts import issue_round as ir
from super_agent.engine_parts.collect import ReadResult

NOW = "2026-12-09T00:00:00+00:00"
THREAD = "owner/demo#7"


class _Store:
    def __init__(self):
        self.events = []

    def log_event(self, row):
        self.events.append(row)

    def types(self):
        return [row.get("type") for row in self.events]


class _Source:
    def title(self, issue):
        return f"Issue {issue}"


def _ctx(**overrides) -> ir.IssueContext:
    """A context whose every seam is a recording stub."""
    calls = []

    def record(name, value):
        def seam(*args, **kwargs):
            calls.append((name, args, kwargs))
            return value
        return seam

    ctx = ir.IssueContext(
        store=_Store(), cfg={"github": {}}, source=_Source(),
        now=lambda: NOW,
        thread_key=lambda issue: THREAD,
        flow_selection=lambda issue: ("standard", ""),
        at_mode=lambda issue: False,
        pause_read=record("pause_read", None),
        note_collected=record("note_collected", True),
        advance_cursor=record("advance_cursor", None),
        drain_queue=record("drain_queue", None),
        append_needs_person=record("append_needs_person", True),
        apply_requirement_comments=record("apply_requirement_comments", None),
        save_requirement_projection=record("save_requirement_projection", None),
        sync_assignments=record("sync_assignments", {"created": []}),
        triage_batch=record("triage_batch", 0),
        probe_fault=lambda: "",
        probe_fatal=lambda: False,
        clear_probe_fault=record("clear_probe_fault", None))
    ctx.calls = calls
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _names(ctx):
    return [name for name, _args, _kwargs in ctx.calls]


class TheFlowGateStopsBeforeAnyRead(unittest.TestCase):
    """The branch decides what the comments mean, so it is answered first."""

    def test_a_conflict_pauses_the_branch_and_stops_the_issue(self):
        ctx = _ctx(flow_selection=lambda issue: ("invalid", "both flow tags"))
        index = {"issues": {}, "assignments": {}}
        summary = {"needs_person": 0}
        out = ir.flow_gate(ctx, 7, index, THREAD,
                           index["issues"].setdefault(THREAD, {}), summary)
        self.assertFalse(out)
        self.assertIn("flow.rejected", ctx.store.types())
        self.assertEqual(index["issues"][THREAD]["state"], "needs_person")
        self.assertEqual(summary["needs_person"], 1)

    def test_a_changed_flow_pauses_the_old_rows_but_keeps_reading(self):
        ctx = _ctx(flow_selection=lambda issue: ("at", ""))
        index = {"issues": {}, "assignments": {}}
        rec = index["issues"].setdefault(THREAD, {"flow": "standard"})
        summary = {"needs_person": 0}
        self.assertTrue(ir.flow_gate(ctx, 7, index, THREAD, rec, summary))
        self.assertIn("flow.changed", ctx.store.types())
        self.assertEqual(rec["flow"], "at")

    def test_a_stopped_flow_never_reaches_the_read(self):
        ctx = _ctx(flow_selection=lambda issue: ("invalid", "both flow tags"))

        def _boom(*_args, **_kwargs):
            raise AssertionError("the read must not run under a stopped flow")

        original = ir.collect_mod.read_issue
        ir.collect_mod.read_issue = _boom
        try:
            ir.run_issue(ctx, 7, {"issues": {}, "assignments": {}},
                         {"issues": {}}, 50, {"issues": 0, "needs_person": 0})
        finally:
            ir.collect_mod.read_issue = original
        self.assertIn("drain_queue", _names(ctx),
                      "the queue slot is released even on the stopped path")


class TheCursorMovesOnlyOverConsumedRows(unittest.TestCase):
    """The two refusals and the one rule, driven through ``read_and_consume``."""

    def _run(self, read, ctx=None):
        ctx = ctx or _ctx()
        index = {"issues": {}, "assignments": {}, "meta": {"round_seq": 1}}
        cursor = {"issues": {THREAD: 3}}
        rec = index["issues"].setdefault(THREAD, {"state": "idle"})
        original = ir.collect_mod.read_issue
        ir.collect_mod.read_issue = lambda *a, **k: read
        try:
            ir.read_and_consume(ctx, 7, index, cursor, 50,
                                {"comments_new": 0, "assignments": 0,
                                 "errors": []}, 10, THREAD, "7", rec)
        finally:
            ir.collect_mod.read_issue = original
        return ctx, cursor

    def test_a_refused_batch_leaves_the_cursor_where_it_was(self):
        read = ReadResult(fresh=[{"id": 4}], batch=object())
        ctx = _ctx(note_collected=lambda *a, **k: False)
        ctx, cursor = self._run(read, ctx)
        self.assertNotIn("advance_cursor", _names(ctx))
        self.assertEqual(cursor["issues"][THREAD], 3)

    def test_a_paused_read_leaves_the_cursor_where_it_was(self):
        ctx, cursor = self._run(ReadResult(skipped=True))
        self.assertNotIn("advance_cursor", _names(ctx))
        self.assertEqual(cursor["issues"][THREAD], 3)

    def test_consumed_rows_advance_through_the_seam(self):
        ctx, _cursor = self._run(ReadResult(fresh=[{"id": 4}], batch=object()))
        self.assertIn("advance_cursor", _names(ctx))

    def test_a_probe_fault_is_reported_once_and_cleared(self):
        ctx = _ctx(probe_fault=lambda: "session probe exploded",
                   probe_fatal=lambda: True)
        summary = {"comments_new": 0, "assignments": 0, "errors": []}
        index = {"issues": {}, "assignments": {}, "meta": {"round_seq": 1}}
        cursor = {"issues": {}}
        original = ir.collect_mod.read_issue
        ir.collect_mod.read_issue = lambda *a, **k: ReadResult()
        try:
            ir.read_and_consume(ctx, 7, index, cursor, 50, summary, 10,
                                THREAD, "7",
                                index["issues"].setdefault(THREAD, {}))
        finally:
            ir.collect_mod.read_issue = original
        self.assertEqual(summary["errors"], ["session probe: session probe exploded"])
        self.assertTrue(summary["source_fatal"])
        self.assertIn("clear_probe_fault", _names(ctx))


class AssignmentSyncFailsClosed(unittest.TestCase):
    """An unreadable stream is a degraded engine, never an empty loop."""

    def _ctx(self, **overrides):
        marks = []
        ctx = ir.AssignmentContext(
            store=_Store(), now=lambda: NOW,
            session_stream=lambda: (_ for _ in ()).throw(OSError("gone")),
            sid_archived=lambda sid: False,
            load_issue_sessions=dict,
            at_mode=lambda issue: False,
            requirement_current=lambda index, thread: None,
            at_sid=lambda thread: "session_at",
            append_needs_person=lambda index, thread, row: True,
            mark_assignments_unreadable=marks.append)
        ctx.marks = marks
        for key, value in overrides.items():
            setattr(ctx, key, value)
        return ctx

    def test_an_unreadable_stream_marks_degraded_and_creates_nothing(self):
        ctx = self._ctx()
        out = ir.sync_assignments(ctx, {"assignments": {}}, THREAD, 7)
        self.assertEqual(out["created"], [])
        self.assertIn("OSError: gone", out["unreadable"])
        self.assertEqual(len(ctx.marks), 1, "one degraded flag, one reason")
        self.assertIn("OSError: gone", ctx.marks[0])
        self.assertIn("assignment.stream_unreadable", ctx.store.types())

    def test_an_unapproved_requirement_refuses_live_bindings(self):
        ctx = self._ctx(
            session_stream=lambda: (Path("events.jsonl"), Path("s.json")),
            at_mode=lambda issue: True, at_sid=lambda thread: "")
        original_live = ir.asg_mod.live_bindings
        original_sync = ir.asg_mod.sync
        ir.asg_mod.live_bindings = lambda *a, **k: [{"sid": "s1"}]
        ir.asg_mod.sync = lambda *a, **k: {"created": [], "updated": [],
                                           "conflict": []}
        try:
            out = ir.sync_assignments(ctx, {"assignments": {}}, THREAD, 7)
        finally:
            ir.asg_mod.live_bindings = original_live
            ir.asg_mod.sync = original_sync
        self.assertTrue(out["requirement_refused"])
        self.assertIn("assignment.requirement_refused", ctx.store.types())
        self.assertEqual(out["created"], [])


class TheEngineKeepsForwarders(unittest.TestCase):
    """The public surface is unchanged: each method delegates to the module."""

    def setUp(self):
        from super_agent.engine import Engine
        self.Engine = Engine

    def test_the_public_methods_delegate(self):
        engine = object.__new__(self.Engine)
        sentinel = [{"x": 1}]
        seen = []
        original = (ir.run_issue, ir.sync_assignments, ir.flow_gate)
        ir.run_issue = lambda *a, **k: seen.append(("run_issue", a[1:]))
        ir.sync_assignments = lambda *a, **k: sentinel
        ir.flow_gate = lambda *a, **k: sentinel
        try:
            engine._issue_context = lambda: None
            engine._assignment_context = lambda: None
            engine._round_issue(7, {}, {}, 50, {})
            self.assertEqual(seen, [("run_issue", (7, {}, {}, 50, {}, 10))],
                             "the forwarder keeps the positional contract")
            self.assertIs(engine._sync_assignments({}, THREAD, 7), sentinel)
            self.assertIs(engine._flow_gate(7, {}, THREAD, {}, {}), sentinel)
        finally:
            (ir.run_issue, ir.sync_assignments, ir.flow_gate) = original

    def test_an_overridden_seam_is_what_runs(self):
        import tempfile
        from pathlib import Path

        from super_agent import config
        from super_agent.store import Store

        with tempfile.TemporaryDirectory() as tmp:
            engine = self.Engine(config.load(None, {"mode": "assist",
                                                    "github": {"source": "none"}}),
                                 Store(Path(tmp)), _Source())
            replacement = lambda index, thread, issue: {"created": []}
            engine._sync_assignments = replacement
            self.assertIs(engine._issue_context().sync_assignments, replacement,
                          "the context must bind the live attribute, not a copy")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
