"""Review routing: one QA verdict, the PM notice, and the supervisor's ring.

These are plain functions over an explicit :class:`ReviewContext`, not methods
of the engine (P4-7 后续队列). The context carries the **values** (the store)
and the **seams** the engine supplies; nothing here reads an attribute of the
engine object, so a fake context can drive every branch.

The rules they keep:

* a **release rings once**. The QA pass and the PM answer to it are two
  comments about one delivery, so both gates read the same ledger
  (``_release_announced``) and the second one is silent - whether it lands in
  this batch or a later round;
* a shippable verdict reaches the supervisor **before** the PM early return,
  under its own action id and its own table: a refused PM attempt must never be
  the reason the supervisor never hears about a release;
* ``at-most-once`` is the attempt counter (``store.action_attempted``), not the
  record's presence, so a crash between dispatch and the ledger costs one
  duplicate and never a lost release.

What is **not** here: what to do after nobody could be told. The refused-verdict
ledger, its retry streak and its one-shot alert live in
:mod:`super_agent.engine_parts.refusal_ledger`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..store import action_id
from .. import markers
from .. import assignments as asg_mod
from . import frame_text as frame_text_mod
from .qa_streak import qa_reject_streak, qa_round


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


#: Why a shippable verdict carries no supervisor record of its own (#169).
#: Stored in ``index["supervisor_routes"][sup:<thread>:<cid>]["skipped"]`` so a
#: reader can tell "deferred to the PM" from "this release already rang" - the
#: two reasons the table has ever held a non-sent row.
SUPERVISOR_DEFERRED = "qa pass defers to pm verdict (#169)"


@dataclass(frozen=True)
class ReviewContext:
    """The store plus the engine seams this module may call, passed explicitly.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._route_review``) is still what runs.
    """

    store: object
    pm_target: Callable[[str, int], dict]
    review_verified: Callable[[str, dict], bool]
    undecidable: Callable[[str, object, str], None]
    sup_eligible: Callable[[dict, dict | None], bool]
    note_undeliverable: Callable[..., None]
    route_pm_delivery_failure: Callable[..., dict]
    append_needs_person: Callable[[dict, str, dict], bool]
    dispatch: Callable[[dict], dict]
    route_action: Callable[..., dict]
    count_route_refusal: Callable[..., None]
    clear_route_refusal: Callable[[dict], None]
    route_pm_frame: Callable[..., dict]
    review_target: Callable[..., tuple]
    clear_refused: Callable[..., int]
    note_refused_after_hold: Callable[..., None]
    route_review: Callable[..., dict]
    arbitrate_review: Callable[..., None]


def _defer_supervisor(ctx: ReviewContext, index: dict, thread: str, cid: int,
                      review: dict) -> None:
    """Record (and log) that a shippable verdict waits for the PM verdict.

    #169 (user ruling 2026-11-30): a shippable verdict is news for the **PM**,
    not for the supervisor. The supervisor is woken once by the PM's own
    verdict, and ``release_frames`` is that one gate's ledger
    (``_settle_frame`` writes it after the PM frame lands). Dispatching here -
    the pre-#169 behaviour - woke the supervisor before any PM had looked.

    The decision is still **recorded**, under the same key and shape the retry
    pass reads: leaving the record out would make
    ``_retry_supervisor_routes`` re-judge the verdict next round.
    """
    sup_key = f"sup:{thread}:{cid}"
    sup_routes = index.setdefault("supervisor_routes", {})
    if not isinstance(sup_routes, dict):
        sup_routes = index["supervisor_routes"] = {}
    sup_rec = sup_routes.get(sup_key)
    sup_rec = sup_rec if isinstance(sup_rec, dict) else None
    if (sup_rec is not None and "sup_eligible" not in sup_rec
            and "fix_needed" not in review):
        ctx.undecidable(thread, cid, sup_key)
    if (ctx.sup_eligible(review, sup_rec)
            and not (sup_rec is not None and sup_rec.get("ok"))):
        if sup_rec is None:
            sup_routes[sup_key] = {
                "thread": thread, "comment_id": cid, "at": _now(),
                "verdict": str(review.get("verdict") or ""),
                "fix_needed": review.get("fix_needed"),
                "sup_eligible": False,
                "skipped": SUPERVISOR_DEFERRED,
                "ok": False}
        ctx.store.log_event({
            "type": "route.supervisor_skipped", "at": _now(),
            "thread": thread, "comment_id": cid, "to": "supervisor",
            "reason": "qa pass defers to the pm verdict (#169)",
            "announced_by": ""})


def _record_route_result(ctx: ReviewContext, index: dict, thread: str,
                         cid: int, route: dict, base: str, result: dict,
                         project: str, verdict: str) -> None:
    """Write the dispatch outcome, the refusal count and the readable rows."""
    route["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    route["refused"] = bool(result.get("refused"))
    route["session_delivery"] = "ring" if result.get("dispatched") else "failed"
    route["action_id"] = result.get("action_id") or base
    # The one place a round learns whether this route was refused. Reading
    # the returned flag, never the wording, keeps the count honest when the
    # refusal text changes; a delivered dispatch ends the run.
    if result.get("dispatched"):
        ctx.clear_route_refusal(route)
    elif result.get("refused") is True:
        ctx.count_route_refusal(index, route, thread, cid, result)
    ctx.store.log_event({
        "type": "route.decided", "at": _now(), "thread": thread,
        "comment_id": cid, "to": "project_pm", "project": project,
        "verdict": verdict,
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "session_delivery": "ring" if result.get("dispatched") else "failed",
        "reason": result.get("reason") or "",
    })
    if not result.get("dispatched"):
        ctx.append_needs_person(index, thread, {
            "comment_id": cid, "reason": "route.undeliverable", "at": _now()})
        ctx.store.log_event({
            "type": "route.undeliverable", "at": _now(), "thread": thread,
            "comment_id": cid, "reason": result.get("reason") or "",
        })


def route_review(ctx: ReviewContext, index: dict, thread: str, issue: int,
                 comment: dict, review: dict, *, log_unverified: bool = True,
                 qa_round: int = 0) -> dict:
    """Send one verdict to the project PM and record the attempt.

    The route record lives in ``index["routes"]`` keyed by thread and comment,
    so a refused or suppressed dispatch can be retried next round under the
    **same** action id - at-most-once is the attempt counter, not the record's
    presence.

    A shippable verdict **does not** reach the supervisor from here (#169): the
    QA frame is a message to the PM, and the supervisor hears about a release
    only through the PM verdict (:meth:`Engine._settle_frame`).

    ``qa_round`` is how many QA verdicts this issue has recorded by the time
    this one is applied; it is carried into the PM frame so the PM can tell
    a first return from a second one and stop dispatching at two (#169).
    """
    cid = int(comment["id"])
    key = f"route:{thread}:{cid}"
    target = ctx.pm_target(thread, issue)
    verified = ctx.review_verified(thread, comment)
    if not verified and log_unverified:
        # Doctor is the only consumer on purpose: a key miss is a warning
        # to look at, not a reason to wake the PM twice for one verdict.
        ctx.store.log_event({
            "type": "review.unverified", "at": _now(), "thread": thread,
            "comment_id": cid, "level": "warn", "consumers": ["doctor"],
            "detail": "the verdict did not name a qa session key of this thread",
        })
    _defer_supervisor(ctx, index, thread, cid, review)
    if (review.get("fix_structured") is False
            and str(review.get("verdict") or "") == "pass"):
        # An unmarked *pass* answers the safe side (work is left), and since
        # #169 a pass defers to the PM verdict for every marker - so nothing
        # is withheld by it. What is still true is that the QA forgot a
        # required field, and that is a person's to fix (#169 QA P2-1).
        #
        # One row per verdict, in the ``[user]`` bucket, through the same
        # dedupe every other "a person must look" row uses.
        ctx.note_undeliverable(
            index, thread, cid,
            "QA 通过但未带 fix_needed 标记；按「有必修项」处理，"
            "PM 已收到结论，请 QA 补标记",
            issue=issue, to="supervisor",
            once_key=f"unmarked:{thread}:{cid}")
    payload = {"thread": thread, "issue": int(issue),
               "review_comment_id": cid,
               "verdict": str(review.get("verdict") or ""),
               "project": target["project"], "pm_sid": target["pm_sid"],
               "sid": target["pm_sid"],
               "qa_round": qa_round,
               "text": frame_text_mod.qa_notice_text(
                   target["project"], issue, cid,
                   str(review.get("verdict") or ""), qa_round),
               "unverified": not verified}
    base = action_id(key, "bus_inject", str(cid))
    routes = index.setdefault("routes", {})
    if routes is None or not isinstance(routes, dict):
        routes = index["routes"] = {}
    if key not in routes:
        routes[key] = {"thread": thread, "comment_id": cid, "at": _now(),
                       "verdict": payload["verdict"], "ok": None,
                       "qa_round": qa_round, "action_id": base}
    route = routes[key]
    if not target["pm_sid"]:
        route.update(ok=False, refused=True, session_delivery="failed")
        ctx.store.log_event({
            "type": "route.decided", "at": _now(), "thread": thread,
            "comment_id": cid, "to": "project_pm",
            "project": target["project"], "verdict": payload["verdict"],
            "dispatched": False, "refused": True,
            "session_delivery": "failed",
            "reason": "no project pm session resolved",
        })
        ctx.route_pm_delivery_failure(index, thread, issue, cid, target)
        ctx.append_needs_person(index, thread, {
            "comment_id": cid, "reason": "route.undeliverable", "at": _now()})
        return {"dispatched": False, "refused": True,
                "reason": "no project pm session resolved", "action_id": base}
    if ctx.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    result = ctx.dispatch(ctx.route_action(
        thread, issue, cid, payload, "event.agent.project_pm",
        target_role=target["target_role"], origin_role=markers.QA.lower(),
        assignment_id=key))
    _record_route_result(ctx, index, thread, cid, route, base, result,
                         target["project"], payload["verdict"])
    return result


def maybe_arbitrate_review(ctx: ReviewContext, index: dict, thread: str,
                           issue: int, comment: dict,
                           assignment: dict) -> None:
    """Every second consecutive QA reject asks the supervisor to arbitrate.

    #169 (user ruling 2026-11-30): the old predicate was ``streak != 2``,
    which rang **once** and then went silent - ``asg_124_worker_3`` took
    seven rejects and asked for arbitration on the second only, so rejects
    three to seven were invisible to everyone. The condition is now "the
    second, fourth, sixth…", which keeps the cadence while leaving the odd
    rounds quiet: a return that has already been escalated is not news.

    The **PM** is not reached from here: the frame is a supervisor frame,
    and the PM learns the same fact from the route it takes next
    (:func:`super_agent.pm_router.next_route` refuses to dispatch once the
    streak reaches two). Two readers, two mechanisms, no second source.
    """
    cid = int(comment["id"])
    streak = qa_reject_streak(assignment)
    if streak < 2 or streak % 2:
        return
    action_key = f"qa_arbitration:{assignment.get('id')}:{cid}"
    text = (f"【QA 仲裁】#{int(issue)} 连续 {streak} 轮退回，最新 QA cid {cid}，"
            "请 supervisor 仲裁；PM 已停止派工")
    ctx.route_pm_frame(
        index, thread, issue, comment,
        {"state": "blocked", "delivery": assignment.get("delivery_comment_id")},
        exception=True, reason=f"{streak} consecutive QA rejects",
        action_key=action_key, body_text=text)


def on_review(ctx: ReviewContext, index: dict, thread: str, issue: int,
              comment: dict, review: dict, summary: dict) -> str:
    """Apply a verdict, then route it. Returns the triage state."""
    cid = int(comment["id"])
    assignment, requirement_error = ctx.review_target(
        index, thread, issue, comment)
    if assignment is None:
        reason = requirement_error or "no active worker assignment"
        ctx.store.log_event({"type": "review.unmatched", "at": _now(),
                             "thread": thread, "comment_id": cid,
                             "reason": reason})
        return "needs_person", reason
    verified = ctx.review_verified(thread, comment)
    moved = asg_mod.on_review(assignment, review, review_cid=cid,
                              verified=verified)
    if moved["changed"]:
        ctx.store.log_event({
            "type": "assignment.qa_review", "at": _now(),
            "assignment": assignment["id"], "thread": thread,
            "comment_id": cid, "status": moved.get("status"),
            "verdict": str(review.get("verdict") or ""),
            "verified": verified,
        })
        # A verdict that was refused earlier and is applied now settles its
        # own refusal. Leaving the row in place would keep telling a person
        # to decide something the engine has just decided - and #65's
        # repaired comment is exactly that case.
        ctx.clear_refused(index, thread, comment_id=cid)
        ctx.arbitrate_review(index, thread, issue, comment, assignment)
    elif moved.get("refused"):
        # A verdict that landed and was **not** applied. Three things are
        # needed here, and none existed before this issue:
        #
        # * the ``review.stale`` reason keeps its own event (doctor reads
        #   it) *and* lands in the refused bucket. Making it an either/or
        #   was how a stale pass stayed half-invisible: a doctor row is not
        #   a person's queue.
        # * the refusal becomes a ``needs_person`` row. A ``consumers`` key
        #   is a routing hint, not a queue - ``brief``/``status`` read
        #   ``index.needs_person``, so a ``[user]`` event with no row was
        #   readable only in the raw log.
        # * the PM hears about it, as a **refusal**. The supervisor does
        #   not: the bell stays silent, which is the part that must not
        #   regress.
        #
        # The row and the event are deduped per ``(thread, cid, reason)``:
        # a refused verdict is re-read every round while the comment stays
        # in the window, and N identical rows is noise, not N problems -
        # but two *different* reasons are two problems.
        reason = str(moved.get("reason") or "")
        if reason == "review.stale":
            ctx.store.log_event({"type": "review.stale", "at": _now(),
                                 "assignment": assignment["id"],
                                 "thread": thread, "comment_id": cid})
        ctx.note_refused_after_hold(index, assignment, thread, cid,
                                    review, moved)
    if not moved.get("refused"):
        # Routing a refused verdict is what made the deadlock complete:
        # the frame said "ready to release" while ``qa_gate`` still had no
        # pass, so the bell rang for a thread that could never complete.
        # Only an **applied** verdict speaks for the thread.
        #
        # A replay speaks for nothing either: same comment, same reading,
        # already answered. Routing it again would ring the PM once per
        # round for a batch that was read before.
        if moved.get("reason") == "same review already recorded":
            return "review", ""
        # The round number travels with the verdict, not with the retry: a
        # re-send of a stored payload has no assignment to count, and the
        # number is a property of the verdict, not of the send (#169).
        ctx.route_review(index, thread, issue, comment, review,
                         qa_round=qa_round(assignment))
    return "review", ""
