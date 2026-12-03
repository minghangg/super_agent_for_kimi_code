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

from super_agent import assignments as asg
from super_agent import config
from super_agent.allowlist import ProjectAllowlist
from super_agent.engine import Engine
from super_agent.engine_parts import closeout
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
