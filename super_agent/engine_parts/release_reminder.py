"""Remind the supervisor once about an Assignment held past its deadline.

Input: :class:`ReminderContext`, an index and the configured timeout. Output:
the number dispatched and the existing event/person rows. Failure: missing start,
missing sid and refused dispatch stay distinct and visible. Both held states are
scanned; status, verdict, close reconciliation and archive state are not changed.
The engine owns identity and dispatch; this module owns the overdue scan.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from ..store import action_id
from . import watchdog as watchdog_mod


@dataclass(frozen=True)
class ReminderContext:
    """The call-time state, notice and dispatch seams used by one scan."""

    store: object
    issue_state: Callable[[object], str]
    supervisor_sid: Callable[[dict], str]
    note_skipped: Callable[..., None]
    note_undeliverable: Callable[..., None]
    dispatch: Callable[[dict], dict]
    now: Callable[[], str]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def timeout_s(engine_cfg: dict) -> float:
    """``engine.release_timeout_s``, defaulted the way the config default is."""
    try:
        return float((engine_cfg or {}).get("release_timeout_s") or 1800)
    except (TypeError, ValueError):
        return 1800.0


def host_context(host, now, issue_state) -> ReminderContext:
    """The call-time notice and dispatch seams, bound per call.

    ``now`` is the host's clock and is also the value the context carries:
    the scan stamps a reminder with the same instant the module is given,
    so a patched clock reaches both halves.
    """
    return ReminderContext(
        store=host.store, issue_state=issue_state,
        supervisor_sid=host._supervisor_sid,
        note_skipped=host._note_skipped,
        note_undeliverable=host._note_undeliverable,
        dispatch=host._dispatch, now=now)


def host_scan(host, now, issue_state, index: dict) -> int:
    """One reminder pass with this host's seams and its configured timeout."""
    return scan(host_context(host, now, issue_state), index,
                timeout=timeout_s(host.cfg.get("engine") or {}))


def scan(ctx: ReminderContext, index: dict, *, timeout: float) -> int:
    """Send one reminder per overdue assignment; returns how many landed."""
    sent = 0
    for aid, rec in watchdog_mod.held_candidates(
            index, issue_state=ctx.issue_state):
        thread = str(rec.get("thread") or "")
        issue = rec.get("issue")
        start = watchdog_mod.release_start(index, thread, rec)
        due, seconds, problem = watchdog_mod.overdue(start, timeout)
        if problem:
            ctx.note_skipped(
                index, aid, thread, rec.get("delivery_comment_id"), problem)
            continue
        if not due:
            continue
        base = action_id(f"release_timeout:{aid}", "bus_inject", start)
        if ctx.store.action_attempted(base) > 0:
            continue
        sid = ctx.supervisor_sid(index)
        if not sid:
            ctx.note_undeliverable(
                index, thread, rec.get("delivery_comment_id"),
                "release timeout with no resolvable supervisor sid",
                issue=issue, assignment=aid, once_key=f"nosid:{aid}:{start}")
            continue
        result = ctx.dispatch({
            "kind": "bus_inject", "event": "event.agent.supervisor",
            "issue": issue, "thread": thread, "input_ref": start,
            "assignment_id": f"release_timeout:{aid}",
            "origin_role": "engine", "target_role": "supervisor",
            "payload": {"thread": thread, "issue": issue,
                        "assignment": aid, "kind": "release_timeout",
                        "status": str(rec.get("status") or ""),
                        "started_at": start, "sid": sid, "at": ctx.now(),
                        "text": f"【超时未关】#{issue} 已滞留 {int(seconds)}s"
                                f"（起点 {start}）"}})
        if not result.get("dispatched"):
            ctx.note_undeliverable(
                index, thread, rec.get("delivery_comment_id"),
                f"release timeout dispatch refused: "
                f"{result.get('reason') or 'unknown'}", issue=issue,
                assignment=aid, once_key=f"timeout:{aid}:{start}")
            continue
        sent += 1
        ctx.store.log_event({
            "type": "release_timeout.reminded", "at": ctx.now(),
            "thread": thread, "assignment": aid,
            "status": str(rec.get("status") or ""), "started_at": start,
            "ok": bool(result.get("ok"))})
    return sent
