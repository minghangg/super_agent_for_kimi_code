"""P4-7 后续队列: the archive/close wiring is a module over a CloseContext.

The rules were already in ``archive``/``close``/``closeout``/``close_loop``.
What these cases pin is the **seam** the move created:

* every function here reads only the context it is handed - a plain stub with
  the same attributes drives it, so nothing reaches back into the engine;
* the engine keeps one forwarder per public entry point, so the call surface
  the suite already uses did not change;
* the seams are resolved at call time, so an instance-level override (a test
  patching ``engine.close_conditions``) is still what runs.

A move that changed event names, ledger keys or the pass order is not a move;
those are pinned by ``test_archive_thread`` and ``test_iss195_engine_closeout``.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from super_agent.engine_parts import close_reconcile as cr

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


class _Stub:
    """The context as a dumb record: proves the module reads nothing else."""

    def __init__(self, **overrides):
        self.store = _Store()
        self.cfg = {"engine": {"max_closed_thread_checks": 5}}
        self.now = lambda: NOW
        self.issue_state = lambda issue: "closed"
        self.binding_roles = lambda thread: []
        self.running_tasks = lambda sid: ([], "")
        self.read_back = lambda sid: True
        self.archive_one = lambda sid: (True, "")
        self.mark_blocked = lambda rec, reason, *, cid=None: None
        self.clear_refused = lambda index, thread, **kw: 0
        self.session_stream = lambda: (Path("e"), Path("s"))
        self.reconcile_stream = lambda events, sessions, _: {"ok": True}
        self.conditions = lambda thread, index: _snap()
        self.reconcile = lambda index, thread: {"thread": thread,
                                                "status": "pending",
                                                "completed": []}
        for key, value in overrides.items():
            setattr(self, key, value)


class _Store:
    def __init__(self):
        self.events = []
        self.saved = 0

    def load_index(self):
        return {"assignments": {}, "meta": {}}

    def save_index(self, index):
        self.saved += 1

    def action_attempted(self, action_id):
        return 0

    def begin_action(self, action_id, **kwargs):
        return action_id

    def mark_done(self, action_id, **kwargs):
        return None

    def mark_uncertain(self, action_id, reason):
        return None

    def prune_attempts(self, action_id):
        return None

    def log_event(self, row):
        self.events.append(row)


def _snap(issue_closed=True, archived=True, idle=True):
    return {"conditions": {"issue_closed": issue_closed,
                           "binding_cleared": True,
                           "sid_archived": archived,
                           "no_running_task": idle},
            "detail": {"issue_state": "closed", "binding_roles": [],
                       "unarchived_sids": [], "running_tasks": [],
                       "tasks_skipped": ""}}


def _row(aid="asg_1", *, status="working", archived="", sid="session_a"):
    return {"id": aid, "thread": THREAD, "issue": 7, "role": "qa", "sid": sid,
            "status": status, "archived_at": archived, "delivery_comment_id": 5,
            "waiting_review_logged": NOW, "tombstone": {}}


class TheContextIsTheWholeInput(unittest.TestCase):
    """No engine, no ``self._foo``: a stub with the same fields is enough."""

    def test_conditions_come_from_the_context_seams(self):
        seen = {}

        def issue_state(issue):
            seen["issue"] = issue
            return "closed"

        ctx = _Stub(issue_state=issue_state,
                    binding_roles=lambda thread: ["qa"],
                    read_back=lambda sid: True,
                    running_tasks=lambda sid: (["t1"], ""))
        snap = cr.close_conditions(
            ctx, THREAD, {"assignments": {"a": _row()}})
        self.assertEqual(seen["issue"], 7)
        self.assertTrue(snap["conditions"]["issue_closed"])
        self.assertFalse(snap["conditions"]["binding_cleared"])
        self.assertFalse(snap["conditions"]["no_running_task"])
        self.assertEqual(snap["detail"]["running_tasks"], ["t1"])

    def test_an_unarchived_sid_short_circuits_before_the_task_probe(self):
        # The task table is not read for a sid whose archive is not confirmed:
        # an archived session answers [] from tasks(), so asking proves nothing.
        asked = []

        def running_tasks(sid):
            asked.append(sid)
            return ["t1"], ""

        ctx = _Stub(read_back=lambda sid: False, running_tasks=running_tasks)
        snap = cr.close_conditions(ctx, THREAD, {"assignments": {"a": _row()}})
        self.assertFalse(snap["conditions"]["sid_archived"])
        self.assertEqual(asked, [])
        self.assertEqual(snap["detail"]["unarchived_sids"], ["session_a"])

    def test_a_thread_with_no_issue_number_is_never_called_closed(self):
        ctx = _Stub(issue_state=lambda issue: "closed")
        index = {"assignments": {"a": {**_row(), "issue": None}}}
        snap = cr.close_conditions(ctx, THREAD, index)
        self.assertFalse(snap["conditions"]["issue_closed"])

    def test_closeouts_use_the_context_conditions_not_a_copy(self):
        calls = []

        def conditions(thread, index):
            calls.append(thread)
            return _snap()

        ctx = _Stub(conditions=conditions)
        index = {"assignments": {"a": _row()}, "meta": {"run_count": 1}}
        out = cr.round_issue_closeouts(ctx, index)
        self.assertEqual([item["archived"] for item in out], [["asg_1"]])
        self.assertEqual(calls, [THREAD])

    def test_an_open_issue_ends_nothing(self):
        ctx = _Stub(issue_state=lambda issue: "open")
        index = {"assignments": {"a": _row()}, "meta": {}}
        self.assertEqual(cr.round_issue_closeouts(ctx, index), [])

    def test_held_threads_use_the_context_reconcile(self):
        seen = []

        def reconcile(index, thread):
            seen.append(thread)
            return {"thread": thread, "status": "pending", "completed": []}

        ctx = _Stub(reconcile=reconcile)
        index = {"assignments": {"a": _row(status="waiting_release")}}
        out = cr.round_closed_threads(ctx, index)
        self.assertEqual(seen, [THREAD])
        self.assertEqual(out[0]["status"], "pending")

    def test_archive_thread_saves_only_when_it_loaded_the_index(self):
        ctx = _Stub()
        cr.archive_thread(ctx, THREAD)
        self.assertEqual(ctx.store.saved, 1)
        cr.archive_thread(ctx, THREAD, {"assignments": {}})
        self.assertEqual(ctx.store.saved, 1, "the round owns its own write")

    def test_reconcile_close_refuses_unfinished_assignments(self):
        ctx = _Stub()
        index = {"assignments": {"a": _row(status="working")}}
        out = cr.reconcile_close(ctx, THREAD, index)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "assignments not completed")


class TheMovedCollectors(unittest.TestCase):
    """The four probes the close domain owns moved with it, still seam-driven."""

    def test_read_back_is_false_on_any_doubt(self):
        class Api:
            def session_info(self, sid):
                raise RuntimeError("network")

        self.assertFalse(cr.read_back(lambda: Api(), "session_a"))

    def test_read_back_reads_the_flag(self):
        class Api:
            def __init__(self, archived):
                self.archived = archived

            def session_info(self, sid):
                return {"archived": self.archived}

        self.assertTrue(cr.read_back(lambda: Api(True), "session_a"))
        self.assertFalse(cr.read_back(lambda: Api(False), "session_a"))
        self.assertFalse(cr.read_back(lambda: None, "session_a"))

    def test_binding_roles_reads_both_key_spellings_in_order(self):
        asked = []

        def keys_of(thread):
            asked.append(thread)
            return ["owner/demo#7", "demo#7"]

        roles = cr.binding_roles(
            THREAD, load_ledger=lambda: {"demo#7": {"qa": {"session": "s"}}},
            keys_of=keys_of)
        self.assertEqual(roles, ["qa"])
        self.assertEqual(asked, [THREAD])

    def test_binding_roles_is_empty_when_no_spelling_matches(self):
        roles = cr.binding_roles(
            THREAD, load_ledger=lambda: {"other#7": {"qa": {}}},
            keys_of=lambda thread: ["owner/demo#7"])
        self.assertEqual(roles, [])

    def test_running_tasks_reports_an_empty_sid_rather_than_idle(self):
        self.assertEqual(cr.running_tasks(""), ([], "no sid"))

    def test_running_tasks_reads_the_session_table(self):
        from super_agent import direct
        original = direct.tasks
        direct.tasks = lambda sid: [{"id": "t1", "status": "running"},
                                    {"id": "t2", "status": "done"}]
        try:
            self.assertEqual(cr.running_tasks("session_a"), (["t1"], ""))
        finally:
            direct.tasks = original

    def test_running_tasks_never_claims_idle_when_unreadable(self):
        from super_agent import direct
        original = direct.tasks

        def boom(sid):
            raise RuntimeError("down")

        direct.tasks = boom
        try:
            running, why = cr.running_tasks("session_a")
        finally:
            direct.tasks = original
        self.assertEqual(running, [])
        self.assertIn("unreadable", why)


class TheEngineKeepsForwarders(unittest.TestCase):
    """The public surface is unchanged: each method delegates to the module."""

    def setUp(self):
        from super_agent.engine import Engine
        self.Engine = Engine

    def test_the_round_passes_delegate(self):
        engine = object.__new__(self.Engine)
        sentinel = [{"thread": THREAD}]
        original = (cr.round_issue_closeouts, cr.round_closed_threads)
        cr.round_issue_closeouts = lambda ctx, index: sentinel
        cr.round_closed_threads = lambda ctx, index: sentinel
        try:
            engine._close_context = lambda: _Stub()
            self.assertIs(engine._round_issue_closeouts({}), sentinel)
            self.assertIs(engine._round_closed_threads({}), sentinel)
        finally:
            cr.round_issue_closeouts, cr.round_closed_threads = original

    def test_an_overridden_seam_is_what_the_pass_runs(self):
        import tempfile

        from super_agent import config
        from super_agent.engine import Engine
        from super_agent.store import Store

        with tempfile.TemporaryDirectory() as tmp:
            engine = Engine(config.load(None, {"mode": "assist",
                                               "github": {"source": "none"}}),
                            Store(Path(tmp)), _NoSource())
            replacement = lambda thread, index: _snap()
            engine.close_conditions = replacement
            self.assertIs(engine._close_context().conditions, replacement,
                          "the context must bind the live attribute, not a copy")


class _NoSource:
    def issues(self):
        return []

    def issue_state(self, number):
        return "unknown"


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
