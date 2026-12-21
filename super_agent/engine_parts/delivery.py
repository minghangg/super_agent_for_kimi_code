"""Match deliveries, move Assignments, and retain their audit records.

Input: index records, parsed delivery markers and explicit routing sinks.
Output: matched coordinates, ``(triage_state, reason)`` and idempotent audit
rows. Failure: unmatched or refused deliveries become visible person items;
long-lived roles use their own route instead of a fabricated Assignment.

Matching uses the strongest coordinate first: an explicit ``delivery:`` id, a
worker delivery cid, its current/last review cid, then the newest earlier
delivery for the legacy format. An explicit coordinate never falls through to
the time guess. The engine owns session lookup and dispatch; this module owns
delivery selection and the waiting-review record.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from ..store import action_id
from . import assistant_delivery as asst_delivery_mod


@dataclass(frozen=True)
class DeliveryContext:
    """Call-time gates and sinks for one worker or long-lived-role delivery."""

    store: object
    at_mode: Callable[[int], bool]
    referenced_assignment: Callable[..., tuple]
    route_assistant_delivery: Callable[..., dict]
    record_waiting_review: Callable[[dict], dict]
    now: Callable[[], str]


def delivery_for(index: dict, thread: str, cid, declared=None,
                 missed=None) -> tuple[int, bool]:
    """``(delivery_id, unlinked)`` for one comment.

    ``unlinked`` is True when the ladder fell through to level 5. The caller
    records that once per ``(thread, cid)`` - the miss is a warning to look at,
    not one line per round - which is why the flag is returned rather than
    logged here.
    """
    if declared is not None:
        return int(declared), False
    try:
        wanted = int(cid)
    except (TypeError, ValueError):
        wanted = -1
    best = None
    eligible = []
    for rec in (index.get("assignments") or {}).values():
        if not isinstance(rec, dict):
            continue
        if str(rec.get("thread") or "") != thread:
            continue
        if str(rec.get("role") or "") != "worker":
            continue
        delivery = rec.get("delivery_comment_id")
        try:
            delivery = int(delivery)
        except (TypeError, ValueError):
            continue
        # The comment is either the delivery itself, or a verdict on it.
        if wanted == delivery:
            return delivery, False
        related = [rec.get("review_comment_id"),
                   rec.get("last_review_comment_id")]
        related_ok = any(str(value) == str(wanted) for value in related
                         if value is not None)
        if related_ok and (best is None or delivery > best):
            best = delivery
        # A PM verdict names no delivery, so it is attributed by time: the
        # release it is about is the newest delivery that already exists when
        # the comment was written. A delivery **after** the comment cannot be
        # what it judged, which keeps the rework case (delivery 9300 judged by a
        # comment at 9200) on the first key.
        if delivery <= wanted:
            eligible.append(delivery)
    if best is not None:
        return best, False
    if eligible:
        return max(eligible), False
    if missed is not None:
        missed.add(f"{thread}|{wanted}")
    return wanted, True


def delivery_or_event(store, now, missed, index: dict, thread: str, cid,
                      declared=None) -> int:
    """The delivery ``cid`` judges, writing the one-time unlinked row.

    The ladder is :func:`delivery_for`; the flag it returns is turned into
    ``release.key_unlinked`` here because the row is a side effect. The miss set
    is still the caller's - whether the row is *new* is a question only the
    caller's own one-shot rule can answer.
    """
    found, unlinked = delivery_for(index, thread, cid, declared, missed=missed)
    if unlinked:
        store.log_event({
            "type": "release.key_unlinked", "at": now(),
            "thread": thread, "comment_id": found,
            "detail": "no worker assignment links this comment to a "
                      "delivery; using the comment as its own release key"})
    return found


@dataclass(frozen=True)
class ReleaseSeams:
    """The store, the clock and the miss set a release id needs.

    ``missed`` is the caller's set of ``(thread, cid)`` pairs already
    reported: the row is written here, but whether it is *new* is a question
    only the caller's own one-shot rule answers.
    """

    store: object
    now: Callable[[], str]
    missed: set


def release_delivery_for(seams: ReleaseSeams, index: dict, thread: str, cid,
                         declared=None) -> int:
    """``delivery_or_event`` bound to one call site's store, clock and set."""
    return delivery_or_event(seams.store, seams.now, seams.missed,
                            index, thread, cid, declared)


def verify_declared(index: dict, thread: str, wanted: int, states,
                    *, owners_of, newest_owner, output_cids) -> dict:
    """Why a ``delivery:`` coordinate cannot be credited, or ``{"ok": True}``.

    The three readers are :mod:`super_agent.assignments`' public functions - the
    coordinate contract (worker delivery first, a QA-only review as the stage
    output) is defined there, and a second implementation here would disagree
    with it the first time that rule changed.

    Dirty data is checked **before** the target is located: if the target were
    found first, two live owners of one cid would let the newest one pass the
    ownership check and ambiguity would be unreachable.

    The refusals have three shapes and the wording must say which one happened -
    "archived" printed for a live assignment is a contradiction a reader cannot
    resolve, so a live owner wins the branch even when an archived one sorts
    first.
    """
    owners = owners_of(index, thread, int(wanted))
    live = [rec for rec in owners if str(rec.get("status") or "") in states]
    if len(live) > 1:
        return {"ok": False, "kind": "ambiguous",
                "detail": (f"delivery #{int(wanted)} belongs to {len(live)} live "
                           "assignments: "
                           + ", ".join(str(r.get("id")) for r in live)),
                "owners": [str(r.get("id")) for r in owners]}
    owner = newest_owner(index, thread, states)
    if owner is None or int(wanted) not in output_cids(owner):
        if not owners:
            detail = f"delivery #{int(wanted)} is not a delivery of this thread"
        elif live:
            detail = (f"delivery #{int(wanted)} belongs to another open "
                      f"assignment {live[0].get('id')} "
                      f"({live[0].get('status')}), which is not this thread's "
                      "newest delivery")
        else:
            detail = (f"delivery #{int(wanted)} belongs to an archived "
                      f"assignment {owners[0].get('id')} "
                      f"({owners[0].get('status')})")
        return {"ok": False, "kind": "unknown", "detail": detail,
                "owners": [str(r.get("id")) for r in owners]}
    return {"ok": True, "owner": owner}


def sup_eligible(review: dict, record: dict | None) -> bool:
    """Does this verdict want the supervisor told?

    ``fix_needed`` is the parser's answer and is recomputed on a fresh parse;
    ``sup_eligible`` on the stored record is the **decision snapshot**, and it is
    the only thing a retry may trust. The retry re-enters with a stub review that
    carries the verdict and nothing else - re-deriving from that stub would answer
    "not eligible" for a release the first round already decided to announce, so
    the notice would be lost by a re-check rather than by a decision.

    Neither answer available means "do not send": guessing here would either
    withhold a release or send a false one.
    """
    if "fix_needed" in (review or {}):
        return (str(review.get("verdict") or "") == "pass"
                and review.get("fix_needed") is False)
    if isinstance(record, dict) and "sup_eligible" in record:
        return bool(record["sup_eligible"])
    return False


def record_waiting_review(store, assignment: dict, *, now: Callable[[], str]) -> dict:
    """Write the waiting-review audit row once per delivery, without a bus send."""
    delivery = assignment.get("delivery_comment_id")
    if delivery is None:
        return {"recorded": False, "reason": "no delivery recorded"}
    key = action_id(assignment["id"], "bus_inject", str(delivery))
    if assignment.get("waiting_review_logged") == key:
        return {"recorded": False, "reason": "already recorded",
                "action_id": key}
    assignment["waiting_review_logged"] = key
    store.log_event({
        "type": "assignment.waiting_review", "at": now(),
        "assignment": assignment["id"], "delivery_comment_id": delivery,
        "action_id": key,
        "requirement_id": assignment.get("requirement_id"),
        "revision": assignment.get("revision"),
        "requirement_hash": assignment.get("requirement_hash"),
        "approval_ref": assignment.get("approval_ref")})
    return {"recorded": True, "action_id": key}


def on_delivery(ctx: DeliveryContext, index: dict, thread: str, issue: int,
                comment: dict, delivery: dict, summary: dict) -> tuple[str, str]:
    """Match one delivery, move its Assignment and retain the audit evidence."""
    cid = int(comment["id"])
    if ctx.at_mode(issue):
        assignment, matched_by = ctx.referenced_assignment(
            index, thread, issue, comment, delivery["name"])
    else:
        assignment, matched_by = asg_mod.match_delivery(
            index, thread, delivery["name"], delivery["marker"])
    if assignment is None:
        if asst_delivery_mod.is_long_lived(delivery["marker"]):
            ctx.route_assistant_delivery(index, thread, issue, comment, delivery)
            return "delivery", ""
        ctx.store.log_event({"type": "assignment.unmatched", "at": ctx.now(),
                             "thread": thread, "comment_id": cid,
                             "marker": delivery["name"], "reason": matched_by})
        return "needs_person", f"unmatched delivery {delivery['name']!r}: {matched_by}"
    moved = asg_mod.on_delivery(assignment, cid, delivery["name"], matched_by)
    if moved["changed"]:
        ctx.store.log_event({
            "type": "assignment.delivery", "at": ctx.now(),
            "assignment": assignment["id"], "thread": thread, "comment_id": cid,
            "matched_by": matched_by,
            "requirement_id": assignment.get("requirement_id"),
            "revision": assignment.get("revision"),
            "requirement_hash": assignment.get("requirement_hash")})
    elif moved.get("refused"):
        ctx.store.log_event({
            "type": "assignment.delivery_refused", "at": ctx.now(),
            "assignment": assignment["id"], "thread": thread,
            "comment_id": cid, "reason": moved.get("reason")})
        return "needs_person", str(moved.get("reason") or "delivery refused")
    ctx.record_waiting_review(assignment)
    return "delivery", ""
