"""Shared fixtures for the #165 tests: keys, a title builder, a live engine.

Split out (round 2 QA P1 fix: the delivery gate refused a 312-logic-line test
file) and, more importantly, because both test files need the **same** line
builder and the same real-``Engine`` harness - two copies would drift the moment
one of them learns a new title shape.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

REPO = "owner/lwa"
KEY = f"{REPO}#155"
SUPERVISOR = "supervisor-6186a44d"
PM = "pm-lwa-3f7c1a90"       # scoped by ``lwa``: the thread is owner/lwa
QA = "qa-lwa-ISS-155"
WORKER = "wk-165-envelope-20261201-cd767c"


def line(who: str, action: str, notify: str = "pm-lwa") -> str:
    """One five-part title, the shape ``markers.parse_five`` reads."""
    return f"[{who}]-[{action}]-[{notify}]-[lwa]-[7261051243] # x"


class LiveEngine:
    """A **real** ``Engine`` with a fake bus - the shape QA round 2 demanded.

    P0-1 was green because the first version replaced ``_route_pm_frame``, the
    one method whose direction was wrong. A stand-in for the thing under test is
    how a 33-pass suite hides a reversed frame, so these tests drive the
    production dispatch path and read what the bus actually received.
    """

    def __init__(self, root: Path, *, supervisor_sid: str = "session_supervisor_live",
                 supervisor_key: str = SUPERVISOR):
        from super_agent import config as cfg_mod
        from super_agent.engine import Engine
        from super_agent.store import Store

        self.sent = []
        self.root = root
        (root / "sessions.json").write_text(json.dumps({
            PM: {"id": "session_pm_live"},
            supervisor_key: {"id": supervisor_sid},
        }), encoding="utf-8")
        cfg = cfg_mod.load(None, {
            "mode": "assist", "github": {"source": "none"},
            "engine": {"allowlist": ["issue_comment.created"],
                       "session_events_path": str(root / "events.jsonl")}})
        bus = mock.Mock()
        bus.healthz.return_value = {"ok": True}
        bus.inject = self._inject
        self.engine = Engine(cfg, Store(root), None, bus)
        self.engine._supervisor_sid = lambda index=None: supervisor_sid
        self.engine._sid_archived = lambda sid: False
        self.engine._session_map = lambda path=None: (
            json.loads((root / "sessions.json").read_text(encoding="utf-8")), "")
        self.events = []

    def _inject(self, event, payload, port=0):
        self.sent.append((event, dict(payload or {})))
        return {"ok": True}
