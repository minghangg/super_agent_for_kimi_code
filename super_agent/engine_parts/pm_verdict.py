"""One ``[PM]`` verdict: applied to the ledger, then turned into a wake.

Why this module exists (P4-7 后续队列): ``_on_pm_verdict`` was a 158-line method
inside a 3.5k-line class, and the two methods it leaned on (``_settle_frame``
and the verdict book) only made sense beside it. The chain it walks is:

1. **escalation** - a ``[PM]`` note that opens with an escalation marker is a
   request for a person, not a state; it rings the exception frame, leaves one
   row, and never reaches the state machine;
2. **authorship** - an unverified ``[PM]`` verdict does not ring: a QA verdict
   that cannot be attributed still moves an assignment, but a ``ready`` wakes a
   person to close an issue and cannot be taken back;
3. **coordinates** - a declared ``delivery:`` must be exactly creditable, an
   AT-mode verdict must carry one, and a verdict about another issue is refused;
4. **ledger** - the verdict is committed (newest comment wins, the stall
   counter is cleared);
5. **frame** - ``working`` is silent, ``ready`` is the release frame, and
   everything else - blocked, unreadable, coordinate-less - is an exception
   frame, because a PM answered and the engine dropped it is the one failure
   nobody can see;
6. **settle** - the dispatch outcome is written back: a landed release writes
   ``release_frames``, a landed-but-unconfirmed send leaves a row, and a
   dispatch that never happened is left to the retry pass.

The invariants that must not move with the code: the four return values
(``working``/``pm_verdict``, ``needs_person``, ``tracked``), every event name,
the one-row-per-``(thread, reason)`` dedupe, and the rule that only a
**dispatched and confirmed** ready frame writes the release ledger.

Plain functions over an explicit :class:`PmContext`, the same shape
``review_routes``, ``at_routes`` and ``close_reconcile`` took. Nothing here
reads an attribute of the engine object; a fake context drives every branch.
The send itself, its retry and the stall alarm live in
:mod:`super_agent.engine_parts.pm_frames`, and the ``release_frames`` table this
module gates on lives in :mod:`super_agent.engine_parts.at_ledger`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from . import delivery as delivery_mod

# Where a ``[QA]`` verdict may find the assignment it judges. Each extra state
# is an **exit** the verdict has to be able to reach, not a looser reading of
# one:
#
# * ``waiting_release`` - the archive pass may run before the verdict exists, so
#   a delivery fully on record can already sit there when its verdict arrives.
# * ``waiting_person`` - an unreadable conclusion (``可过``) parks the delivery
#   here. Without this state the later, correct ``通过`` found no candidate and
#   became ``review.unmatched``: E59 caused the state, E58 made it terminal.
#   Only a newer, readable verdict leaves it (see
#   ``assignments._verdict_after_person``), so an unreadable replay still
#   parks.
#
# ``close_reconcile`` stays out here: that state means the close-out was already
# judged unproven, so a pass there would contradict the evidence chain, and
# ``completed`` stays out for the same reason. ``_review_target`` adds it on its
# own (#210): this list says what a verdict may *move*, not where it may land.
REVIEW_TARGET_STATES = ("working", "waiting_review", "blocked",
                        "waiting_release", "waiting_person")


@dataclass(frozen=True)
class PmContext:
    """The store, the config and the engine seams this module may call.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._release_announced``) is still what
    runs.
    """

    store: object
    cfg: dict
    now: Callable[[], str]
    at_mode: Callable[[object], bool]
    pm_verified: Callable[[str, dict], bool]
    escalation_marker: Callable[..., str]
    escalation_from_supervisor: Callable[..., bool]
    pm_needs_person: Callable[..., None]
    record_verdict: Callable[..., dict]
    route_pm_frame: Callable[..., dict]
    note_undeliverable: Callable[..., None]
    mark_release: Callable[..., dict]
    release_announced: Callable[..., dict | None]
    requirement_event_error: Callable[..., str]


def pm_verdict(index: dict, thread: str) -> dict | None:
    """The PM verdict recorded for ``thread``, if any."""
    record = (index.get("pm_verdicts") or {}).get(thread)
    return record if isinstance(record, dict) else None


def pm_verdict_ahead(index: dict, thread: str, pending) -> bool:
    """Is a PM verdict on this thread known, committed *or* in this batch?

    ``pm_verdicts`` is the committed ledger; ``pending`` is the set of threads
    whose PM verdict is in the batch being read right now. Both count, because
    comments are triaged in id order: a QA pass and the PM answer to it usually
    share a round, and the QA pass is seen first.
    """
    return bool(pm_verdict(index, thread) or thread in pending)


def _verify_delivery(ctx: PmContext, index: dict, thread: str, cid: int,
                     declared_delivery) -> tuple[bool, dict | None, str]:
    """``(ok, owner, detail)`` for a declared ``delivery:`` coordinate."""
    wanted = int(declared_delivery)
    states = REVIEW_TARGET_STATES + ("close_reconcile",)
    check = delivery_mod.verify_declared(
        index, thread, wanted, states,
        owners_of=asg_mod.owners_of_delivery,
        newest_owner=asg_mod.newest_delivery_owner,
        output_cids=asg_mod.assignment_output_cids)
    if not check["ok"]:
        ctx.store.log_event({
            "type": f"pm.delivery_{check['kind']}", "at": ctx.now(),
            "thread": thread, "comment_id": cid, "delivery": wanted,
            "owners": check.get("owners") or []})
        return False, None, check["detail"]
    return True, check.get("owner"), ""


def _escalation(ctx: PmContext, index: dict, thread: str, issue: int,
                comment: dict, verdict: dict, cid: int, escalated: str
                ) -> tuple[str, str]:
    """A ``[PM]`` note that asks for a decision: one row, one frame, no state."""
    # The record keeps ``state=""`` (the frame is an exception, not a verdict -
    # the #75 behaviour the stall watchdog depends on), and the frame is sent
    # here instead of falling through. Falling through used to *also* file a
    # ``pm.verdict[user]`` row, so one request produced two rows: the right one
    # and "the PM's answer could not be read". Measured on #130 cid 7157168563.
    # One request, one row, one frame.
    ctx.store.log_event({
        "type": "pm.escalation", "at": ctx.now(), "thread": thread,
        "comment_id": cid, "marker": escalated})
    if ctx.escalation_from_supervisor(index, comment):
        # The author is the session this frame would wake. Ringing it is a
        # loop, and the row is one nobody can resolve: the request is already
        # on the issue, written by the person the wake would reach. One event,
        # no row, no frame (#140).
        ctx.store.log_event({
            "type": "pm.escalation_self", "at": ctx.now(),
            "thread": thread, "comment_id": cid,
            "detail": "escalation authored by the supervisor sid; "
                      "not routed back to itself"})
        return "tracked", "escalation authored by supervisor"
    reason = f"escalation marker {escalated!r}"
    ctx.pm_needs_person(index, thread, cid, "pm.escalation[user]",
                        reason, verdict)
    ctx.record_verdict(index, thread, verdict, cid)
    result = ctx.route_pm_frame(index, thread, issue, comment, verdict,
                                exception=True, reason=reason)
    return settle_frame(ctx, index, thread, issue, cid, result,
                        exception=True, reason=reason, verdict=verdict,
                        state="")


def on_pm_verdict(ctx: PmContext, index: dict, thread: str, issue: int,
                  comment: dict, verdict: dict) -> tuple[str, str]:
    """Apply one ``[PM]`` verdict and route it.

    Four answers, and only one of them is quiet:

    * ``working`` - the PM says the work is in hand. No frame: waking the
      supervisor to say "nothing new" is the noise that teaches a reader to
      ignore the channel;
    * ``blocked`` - an exception frame;
    * ``ready``   - the release frame (wake the supervisor);
    * unreadable (``""``), or a ``ready`` with no usable coordinate -
      **treated as blocked**. Silence here would be the one failure nobody
      can see: a PM answered and the engine dropped it.
    """
    cid = int(comment["id"])
    state = str(verdict.get("state") or "")
    escalated = ctx.escalation_marker(str(comment.get("body") or ""))
    if escalated and not state:
        return _escalation(ctx, index, thread, issue, comment, verdict, cid,
                           escalated)
    if not ctx.pm_verified(thread, comment):
        # An unverified verdict does not ring. A QA verdict that cannot be
        # attributed still moves an assignment; a PM ``ready`` wakes a
        # person to close an issue and cannot be taken back.
        ctx.store.log_event({
            "type": "pm.unverified", "at": ctx.now(), "thread": thread,
            "comment_id": cid, "consumers": ["doctor"],
            "detail": "the verdict did not name a pm session key of this "
                      "thread"})
        ctx.pm_needs_person(
            index, thread, cid, "pm.verdict_unverified[user]",
            "pm verdict from unverified author", verdict)
        return "needs_person", "pm verdict from unverified author"
    delivery_error = str(verdict.get("delivery_error") or "")
    if delivery_error:
        # The PM named a delivery and it did not parse. Guessing instead is
        # the failure the field exists to remove, so this is a look-at.
        ctx.store.log_event({
            "type": "pm.delivery_bad", "at": ctx.now(), "thread": thread,
            "comment_id": cid, "detail": delivery_error})
        ctx.pm_needs_person(
            index, thread, cid, "pm.verdict[user]", delivery_error, verdict)
        return "needs_person", f"pm verdict: {delivery_error}"
    declared_delivery = verdict.get("delivery")
    owner = None
    if declared_delivery is not None:
        ok, owner, detail = _verify_delivery(
            ctx, index, thread, cid, declared_delivery)
        if not ok:
            ctx.pm_needs_person(index, thread, cid, "pm.verdict[user]",
                                detail, verdict)
            return "needs_person", f"pm verdict: {detail}"
    if ctx.at_mode(issue):
        if declared_delivery is None:
            detail = "AT-mode PM verdict requires an exact delivery coordinate"
            ctx.pm_needs_person(index, thread, cid, "pm.verdict[user]",
                                detail, verdict)
            return "needs_person", detail
        requirement_error = ctx.requirement_event_error(
            index, thread, issue, comment, owner)
        if requirement_error:
            ctx.store.log_event({"type": "pm.requirement_refused",
                                 "at": ctx.now(), "thread": thread,
                                 "comment_id": cid,
                                 "reason": requirement_error})
            ctx.pm_needs_person(index, thread, cid, "pm.verdict[user]",
                                requirement_error, verdict)
            return "needs_person", requirement_error
    named = verdict.get("issue")
    if named is not None and int(named) != int(issue):
        # The verdict speaks about a different issue. Filing it against
        # this thread would close the wrong one.
        ctx.store.log_event({
            "type": "pm.verdict_wrong_issue", "at": ctx.now(),
            "thread": thread, "comment_id": cid, "named_issue": int(named),
            "thread_issue": int(issue)})
        detail = (f"verdict names issue #{int(named)} but thread is "
                  f"#{int(issue)}")
        ctx.pm_needs_person(
            index, thread, cid, "pm.verdict_wrong_issue[user]", detail, verdict)
        return "needs_person", detail
    record = ctx.record_verdict(index, thread, verdict, cid)
    if state == "working":
        ctx.store.log_event({
            "type": "pm.verdict", "at": ctx.now(), "thread": thread,
            "comment_id": cid, "state": state,
            "matched": record["matched"], "frame": "none"})
        return "pm_verdict", ""
    exception = state != "ready"
    reason = ""
    if not state:
        reason = (verdict.get("coords_error")
                  or "no unmarked pm verdict; treated as blocked")
    elif exception:
        reason = "pm reports blocked"
    # A release rings once. ``ready`` is the release frame, so it reads the
    # same ledger the QA pass reads; an exception frame is about the state
    # of the work, not about a release, and is keyed by its verdict.
    if not exception:
        announced = ctx.release_announced(index, thread, cid,
                                          verdict.get("delivery"))
        if announced is not None:
            ctx.store.log_event({
                "type": "route.supervisor_skipped", "at": ctx.now(),
                "thread": thread, "comment_id": cid, "to": "supervisor",
                "reason": "this release already rang",
                "announced_by": str(announced.get("source") or "")})
            return "pm_verdict", ""
    result = ctx.route_pm_frame(index, thread, issue, comment, verdict,
                                exception=exception, reason=reason)
    return settle_frame(ctx, index, thread, issue, cid, result,
                        exception=exception, reason=reason,
                        verdict=verdict, state=state)


def host_settle_frame(host, now, index: dict, thread: str, issue, cid,
                       result: dict, *, exception: bool, reason: str,
                       verdict: dict | None, state: str,
                       key: str = "") -> tuple[str, str]:
    """``settle_frame`` with the host's PM context built per call."""
    from . import context_builders as builders

    return settle_frame(
        builders.pm_context(host, now), index, thread, issue, cid, result,
        exception=exception, reason=reason, verdict=verdict, state=state,
        key=key)


def settle_frame(ctx: PmContext, index: dict, thread: str, issue, cid,
                 result: dict, *, exception: bool, reason: str,
                 verdict: dict | None, state: str,
                 key: str = "") -> tuple[str, str]:
    """Close out one dispatch: ledger, or a row a person can read.

    Three outcomes and no fourth::

        dispatched and ok        -> record the release (ready frames only)
        dispatched, not ok       -> the frame may have landed; a person looks
        not dispatched           -> nothing happened; the next round retries

    The third outcome needs no row of its own: it is "not yet", and the
    attempt counter plus the retry pass own it. The first two are the ones
    that must leave a trace.

    The middle outcome is the reason this exists as one function. It used
    to fall between two ``if``s on the inline path - ``dispatched`` true,
    ``ok`` false (the bus raised after the send) - so the frame was sent,
    the ledger was not written, and nothing was recorded: a release that
    rang and left no trace, or a notice that vanished. Collecting the three
    branch here means a new call site cannot re-open the gap by forgetting
    one of them.
    """
    dispatched = bool(result.get("dispatched"))
    ok = bool(result.get("ok")) if dispatched else False
    if not dispatched:
        if exception:
            # The PM asked for a look and the look could not be sent.
            ctx.note_undeliverable(
                index, thread, cid,
                "pm verdict could not be delivered: "
                f"{result.get('reason') or 'unknown'}", issue=issue,
                to="supervisor", once_key=f"pm:{thread}:{cid}")
            ctx.pm_needs_person(
                index, thread, cid, "pm.verdict[user]",
                (verdict or {}).get("coords_error") or reason, verdict)
            return "needs_person", f"pm verdict: {reason or state}"
        return "pm_verdict", ""
    if not ok:
        # Landed but unconfirmed, or the send raised after counting the
        # attempt: the counter stops a blind repeat, so a person has to
        # decide - silence here is a lost bell.
        ctx.note_undeliverable(
            index, thread, cid,
            "frame was dispatched but the send was not confirmed; it may "
            "or may not have arrived - check before resending",
            issue=issue, to="supervisor",
            once_key=f"uncertain:{key or thread + ':' + str(cid)}")
        return "pm_verdict", ""
    if not exception:
        ctx.mark_release(index, thread, cid, source="pm", comment_id=cid,
                         declared=(verdict or {}).get("delivery"))
    return "pm_verdict", ""
