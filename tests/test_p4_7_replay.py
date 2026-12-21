"""P4-7 后续队列: the replay/status domain is a module over a ReplayContext.

What stayed in ``engine.py`` after the move is wiring: ``_replay_context`` binds
one seam per host member and each public method forwards. What these cases pin is
the **seam** that move created:

* every function here reads only the context it is handed - a plain stub with
  the same attributes drives it, so nothing reaches back into the engine;
* the engine keeps one forwarder per public entry point, so the call surface
  the suite already uses did not change;
* the seams are resolved at call time, so an instance-level override (a test
  patching ``engine._dispatch``) is still what runs.

A move that changed event names, ledger keys or the replay rule is not a move;
those are pinned by ``test_m0``/``test_m0_runtime``/``test_iss130_batch_round``.
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import replay as rp
from super_agent.engine_parts import status_report as sr

NOW = "2026-12-09T00:00:00+00:00"
THREAD = "owner/demo#7"


class _Store:
    """The slice of ``Store`` these functions read, with its calls recorded."""

    def __init__(self, index=None, cursor=None, outbox=None, counters=None,
                 queue=None, unfinished=None):
        self.index = index if index is not None else {"issues": {}, "meta": {}}
        self.cursor = cursor if cursor is not None else {"issues": {}}
        self.outbox = outbox or {}
        self.counters = counters if counters is not None else {"external_actions": 0}
        self.queue = queue or []
        self.unfinished = unfinished or {}
        self.events = []
        self.saved_index = 0
        self.saved_cursor = 0
        self.reconciled = []
        self.done = []

    def load_index(self):
        return self.index

    def save_index(self, index):
        self.saved_index += 1
        self.index = index

    def load_cursor(self):
        return self.cursor

    def save_cursor(self, cursor):
        self.saved_cursor += 1
        self.cursor = cursor

    def load_counters(self):
        return dict(self.counters)

    def cursor_gaps(self, issues):
        return [key for key in ("owner/demo#1", "owner/demo#2")
                if key not in issues]

    def log_event(self, row):
        self.events.append(row)

    def recover_outbox(self):
        return {"replayable": list(self.outbox.get("replayable") or []),
                "reconcile": [], "moved_to_uncertain": []}

    def reconcile_queue(self):
        return list(self.queue)

    def mark_reconciling(self, action_id):
        self.events.append({"type": "mark_reconciling", "action_id": action_id})

    def mark_reconciled(self, action_id, status, reason=""):
        self.reconciled.append((action_id, status, reason))

    def mark_done(self, action_id, **kwargs):
        self.done.append((action_id, kwargs))

    def unfinished_outbox(self):
        return dict(self.unfinished)


class _Source:
    def title(self, issue):
        return f"Issue {issue}"

    def comments(self, issue):
        return []


class _Stub:
    """The context as a dumb record: proves the module reads nothing else."""

    def __init__(self, **overrides):
        self.store = _Store()
        self.cfg = {"github": {"max_comment_pages": 10}}
        self.now = lambda: NOW
        self.thread_key = lambda issue: THREAD
        self.triage = lambda comment: ("tracked", "")
        self.prepared_requirement_error = lambda rec: ""
        self.dispatch = lambda action, reuse_action_id=None: {
            "dispatched": True, "action_id": reuse_action_id}
        self.pause_read = lambda *a, **k: None
        self.append_needs_person = lambda index, thread, row: True
        self.block_cursor = lambda thread: None
        for key, value in overrides.items():
            setattr(self, key, value)


class _Walk:
    """The slice of a paged walk a rebuild reads, without the real fetch."""

    def __init__(self, *, rows, complete, spans, missing=None, pages=None):
        self.rows = rows
        self.pagination_complete = complete
        self.contiguous = complete
        self.reason = "" if complete else "budget"
        self.pages = pages or []
        self._spans = spans
        self._missing = missing

    def observed_spans(self):
        return list(self._spans)

    def missing_page(self):
        return self._missing


class TheContextIsTheWholeInput(unittest.TestCase):
    """No engine, no ``self._foo``: a stub with the same fields is enough."""

    def test_status_reads_the_index_without_writing_it(self):
        index = {"issues": {THREAD: {"needs_person": [
            {"comment_id": 5, "reason": "route.undeliverable", "at": NOW}]}},
            "meta": {}}
        store = _Store(index=index, counters={"external_actions": 3})
        out = sr.status(store, mode="assist")
        self.assertEqual(out["mode"], "assist")
        self.assertEqual(out["external_actions"], 3)
        self.assertEqual([i["comment_id"] for i in out["items"]], [5])
        self.assertEqual(store.saved_index, 0, "status is a read")

    def test_status_outbox_layer_only_adds_the_two_waiting_states(self):
        store = _Store(unfinished={
            "A1": {"status": "waiting_person", "issue": 7},
            "A2": {"status": "uncertain", "issue": 7},
            "A3": {"status": "done", "issue": 7}})
        out = sr.status(store, mode="observe", outbox=True)
        self.assertEqual(sorted(i["action_id"] for i in out["items"]),
                         ["A1", "A2"])

    def test_status_all_tags_the_dismissal_audit(self):
        index = {"issues": {THREAD: {"needs_person": [
            {"comment_id": 5, "reason": "r", "at": NOW}]}},
            "meta": {},
            "needs_person_resolved": {
                f"{THREAD}|5": {"state": "resolved", "at": NOW, "by": "me"}}}
        out = sr.status(_Store(index=index), mode="observe", all=True)
        self.assertEqual(out["items"][0]["state"], "resolved")
        self.assertEqual(out["items"][0]["entry_at"], NOW)
        self.assertEqual(out["items"][0]["resolved_at"], NOW)


class TheReplayRuleIsPinned(unittest.TestCase):
    def test_replay_writes_the_entry_and_advances_the_cursor(self):
        ctx = _Stub()
        ctx.thread_key = lambda issue: "owner/demo#42"
        out = rp.replay(ctx, _Source(), 42)
        self.assertEqual(out["issue"], 42)
        self.assertEqual(ctx.store.saved_index, 1)
        self.assertEqual(ctx.store.saved_cursor, 1)
        self.assertEqual(out["comments"], 0)
        self.assertTrue(any(row["type"] == "replay.rebuilt"
                            for row in ctx.store.events))

    def test_replay_uses_the_context_triage_and_keeps_the_gap(self):
        ctx = _Stub()
        ctx.triage = lambda comment: ("needs_person", "why")
        ctx.thread_key = lambda issue: "owner/demo#42"

        class Source(_Source):
            def comments(self, issue):
                return []

        original = rp.collect_mod.replay_rows
        rp.collect_mod.replay_rows = lambda source, issue, batch: [
            {"id": 5, "body": "x"}]
        try:
            out = rp.replay(ctx, Source(), 42)
        finally:
            rp.collect_mod.replay_rows = original
        self.assertEqual(out["state"], "needs_person")
        self.assertEqual(out["comments"], 1)
        self.assertEqual(len(out["cursor_gap"]), 2,
                         "both untouched threads count")

    def test_replay_prepared_reuses_the_recorded_action_id(self):
        seen = {}

        def dispatch(action, reuse_action_id=None):
            seen["reuse"] = reuse_action_id
            seen["kind"] = action.get("kind")
            return {"dispatched": True}

        ctx = _Stub(dispatch=dispatch)
        ctx.store = _Store(outbox={"replayable": [
            {"action_id": "A1", "verb": "bus_inject", "issue": 7}]})
        out = rp.replay_prepared(ctx)
        self.assertEqual(seen["reuse"], "A1")
        self.assertEqual(seen["kind"], "bus_inject")
        self.assertEqual(out[0]["action_id"], "A1")

    def test_a_superseded_requirement_is_refused_not_dispatched(self):
        called = []
        ctx = _Stub(prepared_requirement_error=lambda rec: "superseded",
                    dispatch=lambda *a, **k: called.append(a) or {})
        ctx.store = _Store(outbox={"replayable": [
            {"action_id": "A1", "verb": "bus_inject", "issue": 7}]})
        out = rp.replay_prepared(ctx)
        self.assertTrue(out[0]["refused"])
        self.assertEqual(called, [], "a refused replay never dispatches")
        self.assertEqual(ctx.store.reconciled[0][1], "done")

    def test_reconcile_never_resends_without_a_probe(self):
        ctx = _Stub()
        ctx.store = _Store(queue=[{"action_id": "A1"}])
        out = rp.reconcile_uncertain(ctx, None)
        self.assertEqual(out[0]["outcome"], "waiting_person")
        self.assertEqual(ctx.store.done, [])

    def test_a_failing_probe_waits_for_a_person(self):
        def probe(rec):
            raise RuntimeError("down")

        ctx = _Stub()
        ctx.store = _Store(queue=[{"action_id": "A1"}])
        out = rp.reconcile_uncertain(ctx, probe)
        self.assertEqual(out[0]["outcome"], "waiting_person")
        self.assertIn("probe failed", out[0]["detail"])


class TheRebuildKeepsTheCursor(unittest.TestCase):
    def test_an_incomplete_walk_does_not_move_the_cursor(self):
        ctx = _Stub()
        ctx.store = _Store(cursor={"issues": {THREAD: 9001}})
        incomplete = _Walk(rows=[{"id": 9001}, {"id": 9002}], complete=False,
                           spans=[(1, 1)], missing=3)

        original = rp.github_source.paged_batch
        rp.github_source.paged_batch = lambda *a, **k: incomplete
        try:
            out = rp.rebuild_issue(ctx, _Source(), THREAD, "probe")
        finally:
            rp.github_source.paged_batch = original
        self.assertFalse(out["ok"])
        self.assertEqual(ctx.store.cursor["issues"][THREAD], 9001)
        self.assertEqual(ctx.store.saved_cursor, 0)
        self.assertEqual(ctx.store.saved_index, 1, "standalone repair writes through")

    def test_a_complete_walk_moves_it(self):
        ctx = _Stub()
        ctx.store = _Store(cursor={"issues": {}})
        complete = _Walk(rows=[{"id": 9001}, {"id": 9002}, {"id": 9003}],
                         complete=True, spans=[(1, 1)],
                         pages=[{"page": 1, "rows": 3, "status": "ok"}])

        original = rp.github_source.paged_batch
        rp.github_source.paged_batch = lambda *a, **k: complete
        try:
            out = rp.rebuild_issue(ctx, _Source(), THREAD, "probe")
        finally:
            rp.github_source.paged_batch = original
        self.assertTrue(out["ok"])
        self.assertEqual(out["cursor_after"], 9003)
        self.assertEqual(ctx.store.cursor["issues"][THREAD], 9003)

    def test_a_round_copy_is_left_to_the_round_write_back(self):
        blocked = []
        ctx = _Stub(block_cursor=lambda thread: blocked.append(thread))
        index, cursor = {"issues": {}}, {"issues": {}}
        incomplete = _Walk(rows=[{"id": 9001}], complete=False, spans=[],
                           missing=2)

        original = rp.github_source.paged_batch
        rp.github_source.paged_batch = lambda *a, **k: incomplete
        try:
            rp.rebuild_issue(ctx, _Source(), THREAD, "probe",
                             index=index, cursor=cursor)
        finally:
            rp.github_source.paged_batch = original
        self.assertEqual(blocked, [THREAD], "the round must not advance the cursor")
        self.assertEqual(ctx.store.saved_index, 0)
        self.assertEqual(ctx.store.saved_cursor, 0)


class TheEngineKeepsForwarders(unittest.TestCase):
    """The public surface is unchanged: each method delegates to the module."""

    def setUp(self):
        from super_agent.engine import Engine
        self.Engine = Engine

    def test_the_public_methods_delegate(self):
        engine = object.__new__(self.Engine)
        sentinel = [{"x": 1}]
        original = (sr.status, rp.replay, rp.replay_prepared,
                    rp.reconcile_uncertain, rp.rebuild_issue)
        sr.status = lambda *a, **k: sentinel
        rp.replay = lambda *a, **k: sentinel
        rp.replay_prepared = lambda *a, **k: sentinel
        rp.reconcile_uncertain = lambda *a, **k: sentinel
        rp.rebuild_issue = lambda *a, **k: sentinel
        try:
            engine._replay_context = lambda: _Stub()
            engine.source = _Source()
            engine.mode = "observe"
            engine.store = _Store()
            self.assertIs(engine.status(), sentinel)
            self.assertIs(engine.replay(1), sentinel)
            self.assertIs(engine.replay_prepared(), sentinel)
            self.assertIs(engine.reconcile_uncertain(None), sentinel)
            self.assertIs(engine.rebuild_issue(THREAD, "x"), sentinel)
        finally:
            (sr.status, rp.replay, rp.replay_prepared,
             rp.reconcile_uncertain, rp.rebuild_issue) = original

    def test_an_overridden_seam_is_what_runs(self):
        import tempfile
        from pathlib import Path

        from super_agent import config
        from super_agent.store import Store

        with tempfile.TemporaryDirectory() as tmp:
            engine = self.Engine(config.load(None, {"mode": "assist",
                                                    "github": {"source": "none"}}),
                                 Store(Path(tmp)), _NoSource())
            replacement = lambda action, **kw: {"dispatched": False}
            engine._dispatch = replacement
            self.assertIs(engine._replay_context().dispatch, replacement,
                          "the context must bind the live attribute, not a copy")


class _NoSource:
    def issues(self):
        return []

    def issue_state(self, number):
        return "unknown"

    def title(self, issue):
        return f"Issue {issue}"


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
