"""Fixture for the overview page cases (#177): one workbench, one clock.

Why a module and not the test file
----------------------------------
``tests/test_workbench_ui_overview.py`` was 376 logic lines with these four
helpers inside it, and ``delivery_check`` refuses a pure function added to a file
over the target — the same rule ``worker.md`` §3.1 applies to product code. The
fixture is also the thing a second overview case file would want, which is the
``≥2 callers`` half of §3.2.

The values are a **portable deployment**: two projects, an archived row that must
not count as in flight, one arbitration frame beside one ordinary PM verdict
frame, and seven events spanning both windows. Anything a case needs to change,
it writes with its own helper.
"""
from __future__ import annotations

from datetime import datetime, timezone

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "alpha": {"repo": "owner/alpha", "cwd": ".", "mode": "assist",
                  "creation_mode": "pm_created", "issues": [1, 2],
                  "actions": ["collect"], "roles": ["worker", "qa"]},
        "beta": {"repo": "owner/beta", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [],
                 "actions": ["collect"], "roles": ["worker"]},
    },
}

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def main_body(page: str) -> str:
    """The rendered body only — the stylesheet's comments mention markup too."""
    return page.split("<main", 1)[-1].split("</main>", 1)[0]


def assignment(aid: str, *, repo="owner/alpha", issue=1, role="worker",
               status="working", key="", updated="2026-12-03T11:00:00+00:00",
               archived=""):
    return {
        "id": aid, "thread": f"{repo}#{issue}", "issue": issue, "role": role,
        "sid": "session_00000000-0000-0000-0000-000000000000",
        "session_key": key, "status": status, "input_comment_id": None,
        "delivery_comment_id": None, "delivery_cids": [], "delivery_marker": "",
        "matched_by": "", "created_at": updated, "updated_at": updated,
        "archived_at": archived, "tombstone": {},
    }


LEDGER = {
    "version": 1,
    "assignments": {
        "asg_1_worker_1": assignment("asg_1_worker_1", key="wk-alpha-1"),
        "asg_2_qa_1": assignment("asg_2_qa_1", issue=2, role="qa",
                                 status="waiting_review", key="qa-alpha-2",
                                 updated="2026-12-03T09:00:00+00:00"),
        "asg_3_worker_1": assignment("asg_3_worker_1", issue=3, status="blocked",
                                     key="", updated="2026-12-01T12:00:00+00:00"),
        # Archived rows must not count as in flight, whatever their status says
        # (ISS-195) — this is the reason the page calls ``closeout.open_now``
        # rather than testing ``status``.
        "asg_4_worker_1": assignment("asg_4_worker_1", issue=4,
                                     archived="2026-12-02T00:00:00+00:00"),
        "asg_5_worker_1": assignment("asg_5_worker_1", repo="owner/beta", issue=5,
                                     status="completed"),
    },
    "issues": {
        "owner/alpha#6": {"state": "idle"},
        "owner/beta#7": {"state": "idle"},
    },
    "pm_frames": {
        "qa_arbitration:asg_1_worker_1:900": {
            "at": "2026-12-03T06:00:00+00:00", "thread": "owner/alpha#1",
            "issue": 1, "exception": True, "comment_id": 900,
        },
        "pm:owner/alpha#1:901": {
            "at": "2026-12-03T07:00:00+00:00", "thread": "owner/alpha#1",
            "issue": 1, "exception": True, "comment_id": 901,
        },
    },
}


def event(kind: str, at: str, **extra) -> dict:
    row = {"type": kind, "at": at, "thread": "owner/alpha#1"}
    row.update(extra)
    return row


#: Events inside and outside the two windows, written oldest-last because that
#: is the order ``read_tail`` returns.
EVENTS = [
    event("thread.completed", "2026-12-03T11:30:00+00:00"),
    event("assignment.qa_review", "2026-12-03T11:00:00+00:00", verdict="reject"),
    event("session.rotated", "2026-12-03T10:00:00+00:00", key="qa-alpha-2"),
    event("assignment.qa_review", "2026-12-03T09:00:00+00:00", verdict="pass"),
    event("close_reconcile.blocked", "2026-12-03T08:00:00+00:00"),
    event("assignment.completed", "2026-12-01T12:00:00+00:00"),
    event("assignment.qa_review", "2026-11-28T12:00:00+00:00", verdict="reject"),
]


def labels_cache() -> dict:
    return {
        "1": [{"name": "stage:on-hold"}],
        "6": [{"name": "stage:on-hold"}],
        "99": [{"name": "stage:on-hold"}],
        "2": [{"name": "flow:standard"}],
    }


def delivery_state(*, stats: dict, pending: dict | None = None) -> dict:
    """A ``delivery_watch_state.json`` body shaped like the writer's.

    ``stats`` is written as given, which is the point: a state file older than
    #163 has **no** ``breaker_dropped`` key, and that absence is what makes the
    page's breaker count ``None`` (QA 7376131271 P1-1).
    """
    return {"pending": dict(pending or {}), "stats": dict(stats),
            "baseline_established": True, "breakers": {}}
