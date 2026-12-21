"""Report supervisor delivery failures and route PM-recipient failures.

Input: explicit Store, per-process notice memory and routing seams. Output:
person/event rows, or the PM-failure dispatch result. Failure: duplicate notices
are suppressed without hiding distinct reasons; missing sids never dispatch.
The engine owns dispatch and identity; this module owns failure record shapes.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import markers, needs
from ..store import action_id
from . import retry as retry_mod


@dataclass(frozen=True)
class SupervisorFailureContext:
    store: object
    noticed: set[str]
    supervisor_sid: Callable[[dict], str]
    note_undeliverable: Callable[..., None]
    route_action: Callable[..., dict]
    dispatch: Callable[[dict], dict]
    now: Callable[[], str]


def note_undeliverable(ctx: SupervisorFailureContext, index: dict, thread: str,
                       comment_id, detail: str, *, issue=None, to="supervisor",
                       assignment: str = "", once_key: str = "") -> None:
    """Write one machine event per notice key and one row per distinct failure."""
    reason = "route.supervisor_undeliverable[user]"
    key = once_key or (f"{thread}|{needs.cid_of(comment_id)}|{assignment}|{detail}")
    if key not in ctx.noticed:
        ctx.noticed.add(key)
        ctx.store.log_event(retry_mod.undeliverable_event_row(
            thread, comment_id, to=to, assignment=assignment,
            issue=issue, detail=detail, now=ctx.now()))
    numbers = index.setdefault("issues", {}).setdefault(
        thread, {"state": "idle", "comments_seen": 0, "needs_person": []})
    row = retry_mod.undeliverable_row(
        numbers.get("needs_person") or [], comment_id=comment_id,
        reason=reason, assignment=assignment, detail=detail,
        cid_of=needs.cid_of, now=ctx.now())
    if row is not None:
        numbers.setdefault("needs_person", []).append(row)


def note_skipped(ctx: SupervisorFailureContext, index: dict, assignment: str,
                 thread: str, comment_id, detail: str) -> None:
    """Record a hold without a usable start, then route its person notice."""
    key = f"skipped:{assignment}"
    if key not in ctx.noticed:
        ctx.noticed.add(key)
        ctx.store.log_event(
            retry_mod.release_skipped_row(thread, assignment, now=ctx.now()))
    ctx.note_undeliverable(index, thread, comment_id, detail,
                           assignment=assignment, once_key=f"notime:{assignment}")


def pm_delivery_failure(ctx: SupervisorFailureContext, index: dict, thread: str,
                        issue: int, cid: int, target: dict) -> dict:
    """Tell the supervisor through the real route that no project PM exists."""
    sid = ctx.supervisor_sid(index)
    if not sid:
        return {"dispatched": False, "reason": "no supervisor sid"}
    project = str(target.get("project") or "")
    key = f"pm_delivery_failed:{thread}:{cid}"
    base = action_id(key, "bus_inject", str(cid))
    if ctx.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    payload = {"thread": thread, "issue": int(issue), "review_comment_id": int(cid),
               "kind": "pm_delivery_failed", "project": project,
               "sid": sid, "at": ctx.now(),
               "text": f"【投递失败】{project}#{int(issue)} 无项目 PM，QA cid {cid}"}
    return ctx.dispatch(ctx.route_action(
        thread, issue, cid, payload, "event.agent.supervisor",
        target_role="supervisor", origin_role=markers.QA.lower(),
        assignment_id=key))


__all__ = ["SupervisorFailureContext", "note_skipped", "note_undeliverable",
           "pm_delivery_failure"]
