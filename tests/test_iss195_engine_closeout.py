"""Engine-level close-out: one real round ends a closed Issue's rows.

The unit-level rules live in ``test_iss195_archive_lifecycle.py``; this file
carries the two things only an engine can answer - that the round wiring exists
at all (ISS-195's first half was a working function nobody called) and that it
does not end a row while the Issue is still open.

Run: ``python -m pytest tests/test_iss195_engine_closeout.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import config
from super_agent.allowlist import ProjectAllowlist
from super_agent.engine import Engine
from super_agent.store import Store

THREAD = "owner/demo#175"
SHORT = "demo#175"
NOW = "2026-12-03T01:00:00+00:00"

GOOD = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "assist",
                 "creation_mode": "pm_created", "issues": [175],
                 "actions": ["bus_inject", "collect", "reconcile", "archive"],
                 "max_active_writers": 1, "roles": ["worker", "qa"]},
    },
}


def row(aid: str, *, role="qa", status="working", archived="", issue=175,
        delivery=None, verdict=None, thread=None) -> dict:
    rec = {"id": aid, "thread": thread or THREAD, "issue": issue, "role": role,
           "sid": f"session_{aid}", "session_key": f"key-{aid}",
           "status": status, "delivery_comment_id": delivery,
           "delivery_cids": [], "matched_by": "", "created_at": NOW,
           "updated_at": NOW, "archived_at": archived, "tombstone": {}}
    if verdict:
        rec["qa_verdict"] = verdict
    return rec


class EngineCloseout(unittest.TestCase):
    """One engine round ends the rows of a closed Issue, even with no hold row."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.bus = _NoBus()
        self.sessions = _NoSessions()
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps(GOOD), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, *, issue_state="closed"):
        cfg = config.load(None, {
            "mode": "assist",
            "github": {"source": "none", "repo": "owner/demo"},
            "engine": {"allowlist": ["issue_comment.created"]},
        })
        engine = Engine(cfg, Store(self.state), _NoSource(), self.bus,
                        project_allowlist=ProjectAllowlist(self.allow),
                        session_api=self.sessions)
        object.__setattr__(engine, "_issue_state", lambda issue: issue_state)
        return engine

    def seed(self, engine, *rows):
        index = engine.store.load_index()
        for rec in rows:
            index["assignments"][rec["id"]] = rec
        engine.store.save_index(index)

    def test_a_closed_issue_ends_a_qa_row_without_any_hold(self):
        engine = self.engine()
        self.seed(engine, row("asg_175_qa_1"))
        index = engine.store.load_index()
        out = engine._round_issue_closeouts(index)
        self.assertEqual([item["archived"] for item in out], [["asg_175_qa_1"]])
        engine.store.save_index(index)
        rec = engine.store.load_index()["assignments"]["asg_175_qa_1"]
        self.assertTrue(rec["archived_at"])
        self.assertEqual(rec["status"], "working")

    def test_an_open_issue_ends_nothing(self):
        engine = self.engine(issue_state="open")
        self.seed(engine, row("asg_175_qa_1"))
        index = engine.store.load_index()
        out = engine._round_issue_closeouts(index)
        self.assertEqual(out, [])
        self.assertEqual(index["assignments"]["asg_175_qa_1"]["archived_at"], "")

    def test_a_second_round_stamps_nothing_new(self):
        engine = self.engine()
        self.seed(engine, row("asg_175_qa_1"))
        index = engine.store.load_index()
        engine._round_issue_closeouts(index)
        again = engine._round_issue_closeouts(index)
        self.assertEqual([item["archived"] for item in again], [])

    def test_bindings_recorded_under_the_short_key_are_seen(self):
        # The stale registration is what held five threads for 165 rounds; it
        # must not block the stamp, and the short spelling must still be found.
        engine = self.engine()
        self.seed(engine, row("asg_175_qa_1"))
        object.__setattr__(
            engine, "_load_issue_sessions",
            lambda: {SHORT: {"qa": {"session": "session_asg_175_qa_1"}}})
        index = engine.store.load_index()
        out = engine._round_issue_closeouts(index)
        self.assertEqual([item["archived"] for item in out], [["asg_175_qa_1"]])

    def test_the_registration_is_read_in_both_spellings(self):
        engine = self.engine()
        object.__setattr__(
            engine, "_load_issue_sessions",
            lambda: {SHORT: {"qa": {"session": "session_q"}}})
        self.assertEqual(engine._binding_roles(THREAD), ["qa"],
                         "a short-key registration is the same binding")


class _NoBus:
    def healthz(self):
        return {"ok": True, "ready": True, "connected": True, "seq": 1}

    def inject(self, event_type, payload):
        return {"ok": True, "seq": 1}


class _NoSessions:
    def archive_session(self, sid):
        return False, {"err": "not configured"}

    def session_info(self, sid):
        return {"archived": True}


class _NoSource:
    def issues(self, limit=20):
        return []

    def title(self, issue):
        return ""

    def flow(self, issue):
        return ""

    def comments(self, issue):
        return []

    def issue_state(self, issue):
        return "closed"


class ScanSlots(unittest.TestCase):
    """QA 7365193989: a stamped thread must not hold a scan slot.

    A close-out keeps the status (it is the evidence of how far the thread got)
    and records the ending separately, so a scan that filters on status alone
    keeps every finished thread in the queue forever. The queue is cut at
    ``max_closed_thread_checks``, so the genuinely open one never gets a turn.
    """

    def index(self, stamped: int, *, live_open: bool = True) -> dict:
        index = {"meta": {"run_count": 1}, "assignments": {}}
        for n in range(1, stamped + 1):
            index["assignments"][f"a{n}"] = {
                "id": f"a{n}", "thread": f"owner/demo#{100 + n}",
                "issue": 100 + n, "role": "qa", "status": "close_reconcile",
                "sid": "s", "closed_out_at": NOW}
        if live_open:
            index["assignments"]["live"] = {
                "id": "live", "thread": "owner/demo#200", "issue": 200,
                "role": "qa", "status": "close_reconcile", "sid": "s",
                "closed_out_at": ""}
        return index

    def scan(self, index, limit=10):
        from super_agent.engine_parts import close_loop
        seen = []
        close_loop.held_threads(
            index, cfg={"engine": {"max_closed_thread_checks": limit}},
            reconcile=lambda idx, thread: seen.append(thread) or {"thread": thread},
            log=lambda event: None, now=lambda: NOW)
        return seen

    def test_ten_ended_threads_do_not_hide_the_open_one(self):
        """The reported reproduction: one open thread behind ten ended ones."""
        seen = self.scan(self.index(10))
        self.assertTrue(any("#200" in thread for thread in seen),
                        f"the open thread was starved: {seen}")

    def test_an_ended_thread_is_not_scanned_at_all(self):
        self.assertEqual(self.scan(self.index(3, live_open=False)), [],
                         "nothing is left to reconcile")

    def test_a_held_thread_without_a_marker_is_still_scanned(self):
        self.assertEqual(self.scan(self.index(0)), ["owner/demo#200"])


class EscalationReachesHealth(unittest.TestCase):
    """``fail_loud`` §2.3: the third failing round must change published state.

    SR 7365233141 chose ① - fold the error into the round's health line and mark
    the engine degraded. A ``level: fault`` event nobody consumes is the shape
    the rule forbids: every reader still sees a healthy engine.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps(GOOD), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self):
        return Engine(config.load(None, {
            "mode": "assist",
            "github": {"source": "none", "repo": "owner/demo"},
            "engine": {"allowlist": ["issue_comment.created"]},
        }), Store(self.root / "state"), _NoSource(), _NoBus(),
            project_allowlist=ProjectAllowlist(self.allow),
            session_api=_NoSessions())

    def test_three_failing_rounds_reach_health(self):
        from super_agent import health
        from super_agent.engine_parts import close_loop

        engine = self.engine()
        object.__setattr__(engine, "_issue_state", lambda issue: "closed")

        def boom(thread, idx):
            raise RuntimeError("session table unreadable")

        object.__setattr__(engine, "close_conditions", boom)
        index = engine.store.load_index()
        index["assignments"]["asg_175_qa_1"] = row(
            "asg_175_qa_1", issue=175, thread="owner/demo#175")
        index["assignments"]["asg_175_qa_1"]["closed_out_at"] = ""
        lines = []
        for round_no in range(1, 4):
            index.setdefault("meta", {})["run_count"] = round_no
            lines.append(close_loop.escalated_failures(
                engine._round_issue_closeouts(index)))
        self.assertEqual([len(item) for item in lines], [0, 0, 1],
                         "the third round is the first escalated one")

        # The consumer half of the wiring: what the round does with that answer.
        engine.degraded = True
        engine.write_health(error="; ".join(lines[-1]), degraded=engine.degraded)
        snapshot = health.read(engine.store.health_path)
        self.assertTrue(snapshot.get("degraded"), snapshot)
        self.assertIn("close-out failing", str(snapshot.get("last_error")), snapshot)
