"""Remind the supervisor once about a thread held too long.

Extracted from ``engine.py`` (#169 QA P0-2): the engine had crossed the ceiling a
prior ticket set on it (``tests/test_iss156_workbench_leg.py``), and the way to
come back under is to move a responsibility out - not to delete logic until the
number falls, which the same repository measures with a separate counter.

What lives here: one scan, one notice per assignment, and the three refusals that
decide whether the notice can be sent at all. What stays on the host: ``store``,
``_dispatch``, ``_supervisor_sid``, the two "a person must read this" writers,
and the configuration. Nothing is read from host state, so the loop is given the
dependencies it uses.

The scan covers **both** held states on purpose: an open Issue turns every
``waiting_release`` into ``close_reconcile`` in the same round, so scanning only
the former watches a set that is empty by design. A reminder never touches
``status``, ``qa_verdict``, the ``close_reconcile`` record or the archive outbox:
reconciliation and reminding stay independent.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..store import action_id
from . import watchdog as watchdog_mod


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def timeout_s(engine_cfg: dict) -> float:
    """``engine.release_timeout_s``, defaulted the way the config default is."""
    try:
        return float((engine_cfg or {}).get("release_timeout_s") or 1800)
    except (TypeError, ValueError):
        return 1800.0


def scan(host, index: dict, *, timeout: float, issue_state, supervisor_sid) -> int:
    """Send one reminder per overdue assignment; returns how many landed.

    ``issue_state`` and ``supervisor_sid`` are callables because both are
    resolved fresh: a closed issue must stop the reminder, and a sid that was
    missing last round may exist now. Everything else is read from ``index``.
    """
    sent = 0
    for aid, rec in watchdog_mod.held_candidates(index, issue_state=issue_state):
        thread = str(rec.get("thread") or "")
        issue = rec.get("issue")
        start = watchdog_mod.release_start(index, thread, rec)
        due, seconds, problem = watchdog_mod.overdue(start, timeout)
        if problem:
            host._note_skipped(
                index, aid, thread, rec.get("delivery_comment_id"), problem)
            continue
        if not due:
            continue
        base = action_id(f"release_timeout:{aid}", "bus_inject", start)
        if host.store.action_attempted(base) > 0:
            continue
        sid = supervisor_sid(index)
        if not sid:
            host._note_undeliverable(
                index, thread, rec.get("delivery_comment_id"),
                "release timeout with no resolvable supervisor sid",
                issue=issue, assignment=aid, once_key=f"nosid:{aid}:{start}")
            continue
        result = host._dispatch({
            "kind": "bus_inject", "event": "event.agent.supervisor",
            "issue": issue, "thread": thread, "input_ref": start,
            "assignment_id": f"release_timeout:{aid}",
            "origin_role": "engine", "target_role": "supervisor",
            "payload": {"thread": thread, "issue": issue,
                        "assignment": aid, "kind": "release_timeout",
                        "status": str(rec.get("status") or ""),
                        "started_at": start, "sid": sid, "at": now(),
                        "text": f"【超时未关】#{issue} 已滞留 {int(seconds)}s"
                                f"（起点 {start}）"},
        })
        if not result.get("dispatched"):
            host._note_undeliverable(
                index, thread, rec.get("delivery_comment_id"),
                f"release timeout dispatch refused: "
                f"{result.get('reason') or 'unknown'}", issue=issue,
                assignment=aid, once_key=f"timeout:{aid}:{start}")
            continue
        sent += 1
        host.store.log_event({
            "type": "release_timeout.reminded", "at": now(),
            "thread": thread, "assignment": aid,
            "status": str(rec.get("status") or ""), "started_at": start,
            "ok": bool(result.get("ok"))})
    return sent
