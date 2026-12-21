"""Deliver legacy supervisor routes and retry only unresolved sends.

Input: explicit Store, identity, dispatch and person-notice seams. Output: the
existing dispatch result and retry count. Failure: missing recipients stay
visible; attempted, closed or undecidable records are not blindly re-sent. The
engine owns routing seams; this module owns the legacy ledger transitions.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import markers, session_events, session_ledger
from . import at_ledger as at_ledger_mod
from . import frame_text as frame_text_mod
from . import issue_state as issue_state_mod
from . import probes, supervisor_identity
from . import retry as retry_mod


@dataclass(frozen=True)
class SupervisorRouteContext:
    store: object
    supervisor_sid: Callable[[dict], str]
    note_undeliverable: Callable[..., None]
    route_action: Callable[..., dict]
    dispatch: Callable[[dict], dict]
    clear_route_refusal: Callable[[dict], None]
    count_route_refusal: Callable[[dict, dict, str, object, dict], None]
    now: Callable[[], str]


@dataclass(frozen=True)
class SupervisorRetryContext:
    store: object
    undecidable: Callable[[str, object, str], None]
    note_undeliverable: Callable[..., None]
    issue_state: Callable[[object], str]
    route_supervisor: Callable[..., dict]
    now: Callable[[], str]


def route_supervisor(ctx: SupervisorRouteContext, index: dict, thread: str,
                     issue: int, comment: dict, review: dict, sup_key: str,
                     sup_base: str) -> dict:
    """Record one legacy supervisor decision before attempting its dispatch."""
    cid = int(comment["id"])
    sup_routes = index.setdefault("supervisor_routes", {})
    if not isinstance(sup_routes, dict):
        sup_routes = index["supervisor_routes"] = {}
    record = at_ledger_mod.supervisor_record(
        sup_routes.get(sup_key), thread=thread, cid=cid, review=review,
        action_id=sup_base, now=ctx.now())
    sup_routes[sup_key] = record
    if ctx.store.action_attempted(sup_base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": sup_base}
    sid = ctx.supervisor_sid(index)
    if not sid:
        record["ok"] = False
        record["undeliverable"] = True
        ctx.note_undeliverable(
            index, thread, cid,
            "no supervisor sid: engine.supervisor_sid is empty and none of "
            "engine.supervisor_keys resolve", issue=issue, to="supervisor",
            once_key=f"sid:{sup_key}")
        return {"dispatched": False, "reason": "no supervisor sid",
                "action_id": sup_base}
    record["undeliverable"] = False
    payload = {"thread": thread, "issue": int(issue), "review_comment_id": cid,
               "verdict": str(review.get("verdict") or ""),
               "fix_needed": bool(review.get("fix_needed")),
               "sid": sid, "at": ctx.now(),
               "text": frame_text_mod.release_text(issue, cid)}
    result = ctx.dispatch(ctx.route_action(
        thread, issue, cid, payload, "event.agent.supervisor",
        target_role="supervisor", origin_role=markers.QA.lower(),
        assignment_id=sup_key))
    record["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    record["refused"] = bool(result.get("refused"))
    record["action_id"] = result.get("action_id") or sup_base
    if result.get("dispatched"):
        ctx.clear_route_refusal(record)
    elif result.get("refused") is True:
        ctx.count_route_refusal(index, record, thread, cid, result)
    ctx.store.log_event({
        "type": "route.decided", "at": ctx.now(), "thread": thread,
        "comment_id": cid, "to": "supervisor", "verdict": payload["verdict"],
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or ""})
    return result


def identity_context(engine, note_malformed, now: Callable[[], str]                     ) -> supervisor_identity.SupervisorIdentityContext:
    """Bind the supervisor identity lookup to the host, per call."""
    return supervisor_identity.SupervisorIdentityContext(
        cfg=engine.cfg,
        resolve_sessions=session_events.resolve_sessions_path,
        session_map=engine._session_map,
        note_malformed=note_malformed,
        log_event=engine.store.log_event, now=now)


def note_malformed_sid(engine, index, sid: str, now: Callable[[], str]) -> None:
    """Report an unusable supervisor sid once; never copy the sid itself."""
    supervisor_identity.note_malformed(
        engine.store, index, sid, full_sid=session_ledger.FULL_SID_RE.match,
        now=now,
        tail=lambda limit: probes.tail_events(engine.store.events_path,
                                              limit=limit))


def supervisor_sid(engine, index, now: Callable[[], str]) -> str:
    """Resolve the supervisor's session id; ``""`` means nobody to ring."""
    return supervisor_identity.supervisor_sid(
        identity_context(
            engine,
            note_malformed=lambda idx, value: note_malformed_sid(
                engine, idx, value, now),
            now=now),
        index)


def undecidable(engine, thread: str, cid, sup_key: str,
                now: Callable[[], str]) -> None:
    """A record without ``sup_eligible`` is not silently "do not send".

    Only reachable when a record was written by something other than
    ``route_supervisor`` (a hand edit) - the normal write always carries the
    snapshot. Logged once per key so a retry loop does not repeat it every
    round; the set of seen keys lives on the engine, so it survives the round.
    """
    if sup_key in engine._undecidable_logged:
        return
    engine._undecidable_logged.add(sup_key)
    engine.store.log_event({
        "type": "route.supervisor_undecidable", "at": now(),
        "thread": thread, "comment_id": cid, "to": "supervisor",
        "detail": "the supervisor record carries no sup_eligible decision",
    })


def route_context(engine, now: Callable[[], str]) -> SupervisorRouteContext:
    """Bind the legacy route's dispatch and refusal seams, per call."""
    return SupervisorRouteContext(
        store=engine.store, supervisor_sid=engine._supervisor_sid,
        note_undeliverable=engine._note_undeliverable,
        route_action=engine._route_action, dispatch=engine._dispatch,
        clear_route_refusal=engine._clear_route_refusal,
        count_route_refusal=engine._count_route_refusal, now=now)


def retry_context(engine, now: Callable[[], str]) -> SupervisorRetryContext:
    """Bind the retry pass's seams; ``undecidable`` stays the host's method."""
    return SupervisorRetryContext(
        store=engine.store, undecidable=engine._undecidable,
        note_undeliverable=engine._note_undeliverable,
        issue_state=issue_state_mod.host_state(engine, now),
        route_supervisor=engine._route_supervisor, now=now)


def retry_supervisor_routes(ctx: SupervisorRetryContext, index: dict) -> int:
    """Retry unresolved legacy records without re-judging their verdicts."""
    sent = 0
    for key, record in sorted((index.get("supervisor_routes") or {}).items()):
        decision = retry_mod.supervisor_candidate(
            record, attempted=ctx.store.action_attempted)
        if decision == "undecidable":
            ctx.undecidable(str(record.get("thread") or ""),
                            record.get("comment_id"), key)
            continue
        if decision != "retry":
            continue
        base = str(record.get("action_id") or "")
        thread = str(record.get("thread") or "")
        cid = record.get("comment_id")
        issue = retry_mod.issue_of(index, thread)
        if issue is None or cid is None:
            ctx.note_undeliverable(
                index, thread, cid,
                "retry cannot resolve the issue for this supervisor record",
                issue=issue, once_key=f"retry-issue:{key}")
            continue
        if ctx.issue_state(issue) == "closed":
            retry_mod.note_closed_route(
                record, ctx.store.log_event, "route.supervisor_skipped_closed",
                thread, issue, cid, ctx.now())
            continue
        review = {"verdict": str(record.get("verdict") or "")}
        result = ctx.route_supervisor(
            index, thread, int(issue), {"id": cid, "body": "", "author": ""},
            review, key, base)
        if result.get("dispatched"):
            sent += 1
    return sent


__all__ = ["SupervisorRetryContext", "SupervisorRouteContext",
           "retry_supervisor_routes", "route_supervisor"]
