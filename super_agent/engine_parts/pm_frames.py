"""The PM → supervisor channel: one frame, its retry, and its stall alarm.

Why this module exists (P4-7 后续队列): ``_route_pm_frame``, ``_retry_pm_frames``
and ``_check_pm_stall`` all answer the same question - "has this thread's PM
answer reached a person?" - and they sat in three separate places inside
``engine.py``. Grouping them makes the channel readable end to end:

* **send** (:func:`route_pm_frame`) - snapshot first, dispatch second, one
  attempt counter per action key. A crash between the two loses one send and
  never the decision;
* **retry** (:func:`retry_pm_frames`) - a refused or suppressed dispatch that
  never counted an attempt is re-sent from the stored snapshot, and a
  successful re-send is a *first* delivery, so it writes the release ledger
  through :func:`super_agent.engine_parts.pm_verdict.settle_frame`;
* **alarm** (:func:`check_pm_stall`) - a thread held after QA passed whose PM
  never spoke gets one exception frame per hold, and :func:`pm_answered` is
  the "spoke" question it asks (the signed ledger first, then the unsigned
  ``needs_person`` rows).

The invariants that must not move: the action keys (``pm:<thread>:<cid>``,
``pm_stall:<thread>:<seq>``), the payload ``kind`` derivation, the
``route.decided`` event, the refusal streak, and the per-hold notice counter.

The verdict that usually *causes* a frame lives in
:mod:`super_agent.engine_parts.pm_verdict`; this module never judges a verdict,
it only delivers one that was already decided.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..store import action_id
from . import at_ledger as at_ledger_mod
from . import frame_text as frame_text_mod
from . import pm_verdict as pm_verdict_mod
from . import retry as retry_mod
from . import watchdog as watchdog_mod


@dataclass(frozen=True)
class PmFrameContext:
    """The store plus the engine seams a PM frame needs, passed explicitly.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._supervisor_sid``) is still what runs.
    """

    store: object
    cfg: dict
    now: Callable[[], str]
    supervisor_sid: Callable[..., str]
    route_action: Callable[..., dict]
    dispatch: Callable[..., dict]
    note_undeliverable: Callable[..., None]
    clear_route_refusal: Callable[[dict], None]
    count_route_refusal: Callable[..., None]
    issue_state: Callable[[object], str]
    pm_answered: Callable[[dict, str], bool]
    pm_pending: Callable[[], set]
    fire_stall: Callable[..., dict]


def pm_frame_text(issue, cid, verdict: dict, *, exception: bool) -> str:
    """Forwarder: the wording lives in ``engine_parts.frame_text``."""
    return frame_text_mod.pm_frame_text(issue, cid, verdict,
                                        exception=exception)


def route_pm_frame(ctx: PmFrameContext, index: dict, thread: str, issue: int,
                   comment: dict, verdict: dict, *, exception: bool,
                   reason: str = "", action_key: str = "",
                   body_text: str = "") -> dict:
    """Send one PM frame on ``event.agent.supervisor``; at most once.

    The record is written **before** the dispatch and carries the decision
    snapshot (``exception``), the same order and the same reason as the QA
    route: a crash between the two loses one send, never the decision, and
    :func:`retry_pm_frames` reads the snapshot back instead of re-judging a
    body it no longer has.
    """
    cid = int(comment["id"]) if comment.get("id") is not None else 0
    key = action_key or f"pm:{thread}:{cid}"
    base = action_id(key, "bus_inject", str(cid))
    frames = index.setdefault("pm_frames", {})
    if not isinstance(frames, dict):
        frames = index["pm_frames"] = {}
    record = at_ledger_mod.frame_record(
        frames.get(key), thread=thread, cid=cid, issue=issue,
        kind="pm_verdict", exception=exception, question_url="",
        text=(body_text or pm_frame_text(issue, cid, verdict,
                                         exception=exception)),
        action_id=base, now=ctx.now(), delivery=verdict.get("delivery"))
    frames[key] = record
    if ctx.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    sid = ctx.supervisor_sid(index)
    if not sid:
        record["ok"] = False
        record["undeliverable"] = True
        ctx.note_undeliverable(
            index, thread, cid,
            "no supervisor sid: engine.supervisor_sid is empty and none of "
            "engine.supervisor_keys resolve", issue=issue, to="supervisor",
            once_key=f"pmsid:{key}")
        return {"dispatched": False, "reason": "no supervisor sid",
                "action_id": base}
    record["undeliverable"] = False
    payload = {"thread": thread, "issue": int(issue),
               "review_comment_id": cid,
               "kind": "qa_arbitration" if action_key.startswith("qa_arbitration:")
                       else ("pm_stall" if action_key.startswith("pm_stall:")
                             else "pm_verdict"),
               "state": str(verdict.get("state") or ""),
               "exception": bool(exception),
               "reason": reason,
               "sid": sid, "at": ctx.now(), "text": record["text"]}
    result = ctx.dispatch(ctx.route_action(
        thread, issue, cid, payload, "event.agent.supervisor",
        target_role="supervisor", origin_role="pm",
        assignment_id=key))
    record["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    record["refused"] = bool(result.get("refused"))
    record["action_id"] = result.get("action_id") or base
    # ISS-74 C(b): this frame follows the same rule as the QA route and the
    # release route - one increment per round while it keeps being refused.
    if result.get("dispatched"):
        ctx.clear_route_refusal(record)
    elif result.get("refused") is True:
        ctx.count_route_refusal(index, record, thread, cid, result)
    ctx.store.log_event({
        "type": "route.decided", "at": ctx.now(), "thread": thread,
        "comment_id": cid, "to": "supervisor", "origin": "pm",
        "state": str(verdict.get("state") or ""),
        "exception": bool(exception),
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or "",
    })
    return result


def retry_pm_frames(ctx: PmFrameContext, index: dict, *,
                    settle: Callable[..., tuple[str, str]]) -> int:
    """Re-send PM frames a refused/suppressed dispatch never sent.

    Same rule as the QA route's retry: the snapshot is the decision, an attempt
    that exists is never repeated, and a record with no snapshot is skipped
    rather than guessed at. A successful re-send is a **first** delivery for the
    release ledger, so it writes it here (``settle``), and ``exception`` frames
    write nothing.

    The candidate rules live in :func:`retry.pm_frame_plan`; this loop owns the
    two side effects (dispatch, ledger) that a retry must not invent.
    """
    sent = 0
    for key, record in sorted((index.get("pm_frames") or {}).items()):
        plan = retry_mod.pm_frame_plan(
            index, key, record, attempted=ctx.store.action_attempted)
        if plan is None:
            continue
        cid = plan["cid"]
        verdict = {"state": "blocked" if plan["exception"] else "ready",
                   "matched": ""}
        result = route_pm_frame(
            ctx, index, plan["thread"], int(plan["issue"]), {"id": cid},
            verdict, exception=plan["exception"], action_key=key,
            body_text=plan["text"])
        settle(index, plan["thread"], plan["issue"], cid, result,
               exception=plan["exception"], reason=plan["reason"],
               verdict={"delivery": plan["delivery"]}, state="", key=key)
        # The outcome is read back **through the table**: ``route_pm_frame``
        # stores a fresh dict under ``key``, so the loop's ``record`` is a
        # stale reference and setting a field on it writes to a copy.
        written = index.get("pm_frames") or {}
        current = written.get(key) if isinstance(written, dict) else None
        if isinstance(current, dict):
            dispatched = bool(result.get("dispatched"))
            current["ok"] = bool(result.get("ok")) if dispatched else False
            if dispatched:
                sent += 1
    return sent


def pm_answered(ctx: PmFrameContext, index: dict, thread: str) -> bool:
    """Did the PM speak on this thread after the delivery it judges?

    The stall watchdog asks "has the PM gone quiet", not "has the PM filed
    a signed verdict". Those were one question until #87 made an unsigned
    verdict *not* a verdict: a PM comment without a session key is dropped
    by ``pm_verified`` before ``record_verdict`` ever runs, so ``pm_verdicts``
    stays empty and this watchdog counted rounds for a PM that had answered.

    Two sources, in this order, and the first one is not optional:

    1. ``pm_verdicts`` / the pending set - the signed path, which is the
       only path that *still* works after #87. A signed verdict writes
       ``pm_verdicts`` and does **not** write a ``needs_person`` row, so
       reading only the rows would make every correctly signed verdict look
       like silence and restart the counter (QA cid 6952398074).
       ``pm_verdict_ahead`` is reused rather than reimplemented, because it
       already carries the in-batch half.
    2. ``needs_person`` rows with a ``pm.*`` reason - the unsigned path.
       The row must be **newer than the delivery**, which is what keeps #71
       counting: it has a pm row but an older one.

    Three of those rows are ``pm.delivery_unknown``: ``#85`` cid
    ``6899552353``, ``#87`` cid ``6920036610``, ``#78`` cid ``6922331512``.
    All three are newer than their own thread's max delivery, and only
    ``#78`` is currently inside a hold, so only it is caught today. When a
    row like that is caught here, the meaning is "the PM spoke and its
    ``delivery:`` coordinate was wrong" - **not** "the PM forgot the key".
    Fixing the coordinate is a different job; silence is not the right
    answer to a PM that talked.

    ``pm.stall`` is excluded by name, not by luck: that reason is written by
    this very watchdog, and reading it back would let the alarm silence
    itself.

    A ``pm.escalation`` row counts too: asking for a person is the PM
    speaking, and it is the louder kind. The catch, stated so the next
    reader is not surprised: one escalation row keeps this hold quiet for
    as long as the row is newer than the delivery, and ``pm_needs_person``
    updates a ``(thread, reason)`` row in place rather than appending, so a
    PM that escalates once and then stops talking is never reported stalled
    for that hold. Leaving the hold clears the counter
    (``check_pm_stall`` pops it), so a new hold starts counting from zero and
    needs a fresh PM row to go quiet again.
    """
    if pm_verdict_mod.pm_verdict_ahead(index, thread, ctx.pm_pending()):
        return True
    return watchdog_mod.pm_spoke(
        [rec for rec in (index.get("assignments") or {}).values()
         if isinstance(rec, dict) and str(rec.get("thread") or "") == thread],
        ((index.get("issues") or {}).get(thread) or {}).get("needs_person") or [])


def pm_stall_text(thread: str, issue, rounds: int) -> str:
    return f"【PM 停摆】#{int(issue or 0)} QA 已通过，但 {rounds} 轮无 PM 结论"


def check_pm_stall(ctx: PmFrameContext, index: dict) -> int:
    """Ask once about a thread where QA passed and the PM never answered.

    A release held in ``waiting_release``/``close_reconcile`` is waiting for
    a person to close it. The PM verdict is the new gate in front of that
    person, so a PM that stops answering turns into a **silent** hold - the
    exact failure mode this engine is built to make visible.

    Counting is by **round**, not by wall clock: a round is the unit the
    engine actually acts in, and ``pm_stall_rounds`` rounds at the default
    60s poll interval is roughly that many minutes. The counter is per
    thread, reset by any PM verdict (``record_verdict``) and by leaving the
    held states.

    **Each hold is its own notice.** The action id carries a per-thread
    ``hold_seq`` that only moves when the thread leaves the held states and
    comes back, so a second stuck release is reported instead of being
    swallowed by the first one's attempt counter. Inside one hold the
    ``fired`` flag keeps it to one frame and one ``needs_person`` row.

    The default is **15 rounds** (about 15 minutes at the 60s interval).
    ``engine.release_timeout_s`` is 1800s = 30 rounds, so 15 sits **inside**
    it: the PM is asked first, and only a thread that is still held after
    that gets the release-timeout reminder. Equal defaults would put two
    frames on the same round for the same thread.
    """
    engine_cfg = ctx.cfg.get("engine") or {}
    try:
        limit = int(engine_cfg.get("pm_stall_rounds") or 15)
    except (TypeError, ValueError):
        limit = 15
    if limit <= 0:
        return 0
    stall = watchdog_mod.table(index, "pm_stall")
    held = watchdog_mod.pm_held(index, issue_state=ctx.issue_state)
    for thread in list(stall):
        if thread not in held:
            # Left the hold: the next hold is a new notice, so the seq
            # moves and the old attempt counter no longer swallows it.
            watchdog_mod.bump_hold_seq(index, "pm_stall_seq", thread)
            stall.pop(thread, None)
    fired = 0
    for thread, (aid, rec) in sorted(held.items()):
        if ctx.pm_answered(index, thread):
            stall.pop(thread, None)
            continue
        entry = watchdog_mod.round_count(stall.get(thread), thread, ctx.now())
        stall[thread] = entry
        if not watchdog_mod.due(entry, limit):
            continue
        issue = rec.get("issue")
        comment_id = rec.get("delivery_comment_id")
        seq = watchdog_mod.hold_seq(index, "pm_stall_seq", thread)
        stall[thread] = ctx.fire_stall(
            index, thread, issue=issue, comment_id=comment_id, seq=seq,
            table="pm_stall_seq", entry=entry, kind="pm",
            assignment=aid,
            body_text=pm_stall_text(thread, issue, entry["rounds"]),
            row_reason="pm.stall[user]",
            row_detail=f"QA 通过后 {entry['rounds']} 轮无 PM 结论")
        fired += 1
    return fired
