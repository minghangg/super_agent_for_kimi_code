"""The one exit to the outside world: gates, identity, and the outbox ledger.

Why this module exists (P4-7 后续队列): ``Engine._dispatch`` was the only place
that performs an external action, and it carried three jobs at once - the three
pre-flight gates, the attempt identity, and the outbox bookkeeping around the
call. The order is the contract, so it belongs in one readable function beside
its data rather than as a method of a 3k-line class.

The order is load-bearing:

1. **gates** - a QA verdict never goes to the worker it judges, observe mode
   performs nothing, and an archived target is refused. The archive refusal is
   logged **once** per identity and never marked permanent: archive is
   reversible, so ``restore`` must make the route deliverable again;
2. **project allowlist** - an unlisted issue or action never becomes an
   external action, and the refusal carries the policy's own wording;
3. **``prepared`` first** - the attempt record is persisted *before* the call,
   then the external-action counter moves, then the action runs. Counting
   before the attempt is deliberate: an action that was enabled and attempted
   is an external action even when the remote end refuses it;
4. **one attempt, one key** - a second attempt of the same base id gets a
   ``#<n>`` suffix from ``StoreOutbox.begin``, so it can never overwrite an
   ``uncertain`` record. ``reuse_action_id`` replays a ``prepared`` record
   (startup recovery) instead of opening a new attempt;
5. **no blind retry** - a call that raises leaves the record ``uncertain`` for
   reconciliation, never ``done`` and never re-sent from here.

What must not move with the code: the returned dict shape (``dispatched`` /
``ok`` / ``error`` / ``refused`` / ``reason`` / ``external_actions_total``),
every event name (``route.refused``, ``dispatch.suppressed``,
``dispatch.archived_sid``), and the rule that a refusal writes no attempt.

Plain functions over an explicit :class:`DispatchContext`. Nothing here reads
an attribute of the engine object, so a fake context drives every branch, and
the engine binds one seam per host member at call time - an instance-level
override (``engine._sid_archived = ...``) is still what runs.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..store import action_id


@dataclass(frozen=True)
class DispatchContext:
    """The store, the switch and the engine seams this module may call.

    Every seam is resolved by the engine when the context is built, which is
    per call, so a test that replaces ``engine.dispatch_enabled``,
    ``engine.bus`` or ``engine._sid_archived`` is still what runs.
    """

    store: object
    now: Callable[[], str]
    dispatch_enabled: bool
    mode: str
    allowlist_allows: Callable[[object, object], tuple]
    action_name: Callable[[dict], str]
    sid_archived: Callable[[str], bool]
    note_refusal: Callable[[str, dict], None]
    bus: object | None
    note_success: Callable[[str], None]


def dispatch_refusal(action: dict, *, dispatch_enabled: bool, mode: str,
                     sid_archived) -> dict | None:
    """The three gates ``dispatch`` applies **before** any side effect.

    Returns ``{"refused": bool, "reason": str}`` plus, for an archived target,
    the sid the caller must log once - or ``None`` when the action may proceed.

    The order is the contract and each gate exists for its own reason:

    1. **a verdict never goes to the worker it judges** - that covers the
       engine's own routing path; a process talking to the session API directly
       is outside this gate;
    2. **dispatch disabled** - observe mode performs no external action;
    3. **the target session is archived** - a refusal here is not an external
       action and leaves no attempt behind, and it is logged **once** (archive
       is reversible, so it is not a permanent refusal: marking the record would
       kill a route a ``restore`` makes deliverable again).

    The allowlist is checked by the caller, because its verdict carries the
    refusal wording that policy owns.
    """
    origin = str(action.get("origin_role") or "")
    target = str(action.get("target_role") or "")
    if origin == "qa" and target == "worker":
        return {"refused": True, "reason": "qa verdict routed to a worker",
                "gate": "qa_to_worker"}
    if not dispatch_enabled:
        return {"refused": False, "reason": "dispatch disabled",
                "gate": "disabled", "mode": mode}
    sid = str((action.get("payload") or {}).get("sid") or "")
    if sid and sid_archived(sid):
        return {"refused": True, "reason": "target session is archived",
                "gate": "archived", "sid": sid}
    return None


def allowlist_action(action: dict) -> str:
    """Allowlist action name: explicit ``action``, else the action kind."""
    explicit = action.get("action")
    return str(explicit) if explicit else str(action.get("kind") or "")


def dispatch(ctx: DispatchContext, action: dict, *,
             reuse_action_id: str | None = None) -> dict:
    """Run one action through the gates, the ledger and the call.

    ``reuse_action_id`` replays an existing ``prepared`` record (startup
    recovery) instead of opening a new attempt.
    """
    # A verdict never goes to the worker it judges. This covers only the
    # engine's own routing path; a process that talks to the session API
    # directly is outside this gate - see the engine module docstring.
    gate = dispatch_refusal(
        action, dispatch_enabled=ctx.dispatch_enabled, mode=ctx.mode,
        sid_archived=ctx.sid_archived)
    if gate is not None:
        if gate["gate"] == "qa_to_worker":
            ctx.store.log_event({
                "type": "route.refused", "at": ctx.now(),
                "action": action.get("kind"), "issue": action.get("issue"),
                "thread": action.get("thread"),
                "origin_role": action.get("origin_role"),
                "target_role": action.get("target_role"),
                "reason": gate["reason"]})
            return {"dispatched": False, "refused": True,
                    "reason": gate["reason"]}
        if gate["gate"] == "disabled":
            ctx.store.log_event({
                "type": "dispatch.suppressed", "at": ctx.now(),
                "mode": gate.get("mode"), "action": action.get("kind"),
                "issue": action.get("issue")})
            return {"dispatched": False, "reason": gate["reason"]}
        # Refused every round, but **logged once**: archive is a reversible
        # operational act, so this is not a permanent refusal.
        ctx.note_refusal(gate["sid"], action)
        return {"dispatched": False, "refused": True,
                "reason": gate["reason"]}

    verb = str(action.get("kind") or "")
    issue = action.get("issue")
    allowed, reason = ctx.allowlist_allows(issue, ctx.action_name(action))
    if not allowed:
        ctx.store.log_event({
            "type": "dispatch.refused", "at": ctx.now(), "action": verb,
            "issue": issue, "reason": reason,
        })
        return {"dispatched": False, "reason": reason, "refused": True}

    aid = reuse_action_id or action_id(
        action.get("assignment_id"), verb,
        str(action.get("input_ref") or issue or ""))
    prepared = ctx.store.begin_action(
        aid, verb=verb, kind=verb,
        assignment_id=action.get("assignment_id"),
        input_ref=str(action.get("input_ref") or issue or ""),
        payload=action.get("payload") or {},
        issue=issue,
        reuse=bool(reuse_action_id))
    # A second attempt of the same action carries a ``#<n>`` suffix; every
    # later transition must use that key or it would resurrect the base id
    # and overwrite the earlier (possibly ``uncertain``) record.
    aid = str(prepared["action_id"])
    total = ctx.store.bump_external_actions()
    ctx.store.mark_in_flight(aid)
    ok, err = False, ""
    try:
        if action.get("kind") == "bus_inject":
            if ctx.bus is None:
                raise RuntimeError("no bus client configured")
            reply = ctx.bus.inject(str(action.get("event")),
                                   action.get("payload") or {})
            if isinstance(reply, dict) and reply.get("ok") is False:
                raise RuntimeError(
                    str(reply.get("error") or "bus refused the event"))
            ok = True
        else:
            raise RuntimeError(f"unknown action kind {action.get('kind')!r}")
    except Exception as exc:  # noqa: BLE001  a failed action must not abort the round
        err = f"{type(exc).__name__}: {exc}"
    if ok:
        ctx.note_success(ctx.now())
        ctx.store.mark_done(aid)
    else:
        ctx.store.mark_uncertain(aid, err)
    ctx.store.log_outbox({
        "at": ctx.now(), "kind": action.get("kind"), "issue": issue,
        "event": action.get("event"), "ok": ok, "error": err,
        "action_id": aid, "external_actions_total": total,
    })
    return {"dispatched": True, "ok": ok, "error": err,
            "external_actions_total": total}


__all__ = ["DispatchContext", "allowlist_action", "dispatch",
           "dispatch_refusal"]
