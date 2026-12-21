"""Retry stored review routes and supersede their obsolete person rows.

Input: an explicit context of call-time engine seams and a Store-like public
surface. Output: the number dispatched; route and needs ledgers are mutated as
before. Failure: attempted, closed and permanently refused routes stop retrying;
malformed routes are skipped. The engine owns dispatch and issue-state reads.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import needs
from . import retry as retry_mod


@dataclass(frozen=True)
class RouteRetryContext:
    """The side effects and routing decisions one retry pass may use."""

    store: object
    issue_state: Callable[[object], str]
    route_review: Callable[..., dict]
    permanent_refusal: Callable[[str], bool]
    append_needs_person: Callable[[dict, str, dict], None]
    supersede: Callable[[dict, str, object, str], None]
    now: Callable[[], str]


def host_retry_routes(host, now, issue_state, index: dict) -> int:
    """``retry_routes`` with this host's review, person and supersede seams."""
    return retry_routes(
        RouteRetryContext(
            store=host.store, issue_state=issue_state,
            route_review=host._route_review,
            permanent_refusal=host.is_permanent_refusal,
            append_needs_person=host._append_needs_person,
            supersede=host._supersede_route, now=now),
        index)


def retry_routes(ctx: RouteRetryContext, index: dict) -> int:
    """Re-send only refused or suppressed routes that never made an attempt."""
    sent = 0
    for key, route in sorted((index.get("routes") or {}).items()):
        if not retry_mod.route_candidate(route):
            continue
        base = str(route.get("action_id") or "")
        if base and ctx.store.action_attempted(base) > 0:
            continue
        cid = route.get("comment_id")
        thread = str(route.get("thread") or "")
        issue = retry_mod.issue_of(index, thread)
        if issue is None:
            continue
        if ctx.issue_state(issue) == "closed":
            retry_mod.note_closed_route(
                route, ctx.store.log_event, "route.skipped_closed_issue",
                thread, issue, cid, ctx.now())
            continue
        review = {"verdict": str(route.get("verdict") or "")}
        result = ctx.route_review(
            index, thread, int(issue), {"id": cid, "body": "", "author": ""},
            review, log_unverified=False, qa_round=int(route.get("qa_round") or 0))
        if result.get("dispatched"):
            sent += 1
            ctx.supersede(index, thread, cid, base)
        elif ctx.permanent_refusal(str(result.get("reason") or "")):
            retry_mod.permanent_route(
                route, str(result.get("reason") or ""), ctx.now())
            ctx.store.log_event({
                "type": "route.refused_permanent", "at": ctx.now(),
                "thread": thread, "issue": int(issue), "comment_id": cid,
                "reason": route["permanent_reason"],
                "level": "warn", "consumers": ["doctor"]})
            ctx.append_needs_person(index, thread, {
                "comment_id": cid,
                "reason": "route.refused_permanent: " + route["permanent_reason"],
                "at": ctx.now()})
    return sent


def supersede_route(store, index: dict, thread: str, cid, base: str,
                    *, now: Callable[[], str]) -> None:
    """Mark this route's old undeliverable rows superseded, once."""
    rows = [entry for entry in
            ((index.get("issues") or {}).get(thread) or {}).get("needs_person") or []
            if needs.cid_of(entry) == needs.cid_of(cid)
            and str(entry.get("reason") or "") == "route.undeliverable"]
    if not rows:
        return
    marked = needs.mark(index, thread, cid, state=needs.SUPERSEDED, by="engine",
                        reason="route.undeliverable",
                        superseded_by=str(base or ""), entries=len(rows))
    if not marked.get("changed"):
        return
    store.log_event({
        "type": "needs_person.superseded", "at": now(), "thread": thread,
        "comment_id": needs.cid_of(cid), "reason": "route.undeliverable",
        "by": "engine", "superseded_by": str(base or ""),
        "keys": [thread], "entries": len(rows),
        "already": [], "entries_skipped": 0})


__all__ = ["RouteRetryContext", "host_retry_routes", "retry_routes",
           "supersede_route"]
