"""Ledger fixtures for the per-project grouping cases (#178).

Why a module
------------
``assignment()``, ``issue()`` and the two payloads sat in
``test_iss178_project_view.py``, which is past 300 logic lines — the same shape
``worker.md`` §3.1 refuses in product code, and the reason :mod:`page_support`
exists for the page suites. They are test scaffolding: nothing under
``super_agent`` imports this, and the product code must not learn a second shape
of an index record from a test.

The four shapes are the ledger's own: an assignment row, an ``issues`` record,
the ``close_reconcile`` row and a whole index document. Keeping them here means
a case that needs a slightly different document overrides one field of the base
rather than restating the other forty.
"""
from __future__ import annotations

#: A complete, readable index document for one project. Every case starts from a
#: copy of this and changes one field, so a new test cannot accidentally drop a
#: table the page reads.
LEDGER = {
    "version": 1,
    "assignments": {},
    "issues": {},
    "close_reconcile": {},
    "pm_verdicts": {},
    "routes": {}, "pm_frames": {}, "release_frames": {}, "supervisor_routes": {},
    "at_frames": {}, "at_verdicts": {},
}


def assignment(aid: str, *, thread="owner/alpha#1", role="worker",
               status="working", key="wk-alpha-1",
               updated="2026-12-01T00:00:00+00:00") -> dict:
    """One assignment row, with the fields the page publishes and no others."""
    return {"id": aid, "thread": thread, "role": role, "status": status,
            "session_key": key, "created_at": updated, "updated_at": updated,
            "archived_at": "", "delivery_cids": []}


def issue(state="tracked", *, last="2026-12-02T00:00:00+00:00", title="",
          needs=None) -> dict:
    """One ``issues`` record: the engine's per-thread bookkeeping."""
    return {"state": state, "title": title, "last_event_ts": last,
            "needs_person": list(needs or [])}


def base_ledger() -> dict:
    """The document the grouping cases share: one live, one quiet, one held, one
    closed thread, plus one thread belonging to another project."""
    ledger = {
        "version": 1,
        "assignments": {"asg_1": assignment("asg_1")},
        "issues": {
            "owner/alpha#1": issue(title="live one"),
            "owner/alpha#2": issue(
                "needs_person", last="2026-11-20T00:00:00+00:00",
                title="quiet one",
                needs=[{"at": "2026-11-21T00:00:00+00:00",
                        "reason": "pm.verdict_unverified[user]",
                        "comment_id": 999}]),
            "owner/alpha#3": issue(title="held one"),
            "owner/alpha#4": issue(title="closed one"),
            "owner/beta#5": issue(title="other project"),
        },
        "close_reconcile": {
            "owner/alpha#4": {"status": "completed",
                              "checked_at": "2026-12-02T00:00:00+00:00",
                              "first_checked_at": "2026-12-01T00:00:00+00:00"},
        },
        "pm_verdicts": {"owner/alpha#4": {"comment_id": 777, "state": "ready"}},
        "routes": {}, "pm_frames": {}, "release_frames": {},
        "supervisor_routes": {}, "at_frames": {}, "at_verdicts": {},
    }
    return ledger


__all__ = ["LEDGER", "assignment", "base_ledger", "issue"]
