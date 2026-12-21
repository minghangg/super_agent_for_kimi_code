"""The AT (approval gate) router: verdicts in, frames out, one stall alarm.

Extracted from ``engine.py`` under the QA charter's rule for an over-limit file
(``rules/charters/qa.md`` §3.6): a touched module over 300 lines must end at or
below 95% of its size before the change. The first cut was a mixin
(``AtRoutes``); P4-7 turned it into **plain functions over an explicit
:class:`AtContext`**, the same shape ``review_routes`` took, because a mixin
reaches into its host through ``self`` and cannot be driven by a fake.

What lives here and why together: an ``[AT]`` verdict is applied, the frame that
carries it is sent at most once, and a registered AT that stops answering is
asked about once. All three answer the same question - "does a person still need
to hear about this gate?" - and none of them touches the round's cursor.

The frame ledger itself (the key namespace, the one-shot record) lives in
:mod:`super_agent.engine_parts.at_ledger`, next to the writer that already owns
that table. The engine keeps its ``_at_frame_key`` / ``_at_announced`` /
``_mark_at_frame`` forwarders, so the call surface every test uses is unchanged.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import issuekey, requirements
from ..store import action_id
from . import at_ledger as at_ledger_mod
from . import frame_text as frame_text_mod
from . import retry as retry_mod
from . import watchdog as watchdog_mod


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class AtContext:
    """The store, the config and the engine seams this module may call.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._load_issue_sessions``) is still what
    runs. Nothing here reads an attribute of the engine object.
    """

    store: object
    cfg: dict
    at_verified: Callable[[str, dict], bool]
    pm_needs_person: Callable[..., None]
    at_mode: Callable[[object], bool]
    requirement_current: Callable[[dict, str], dict | None]
    record_verdict: Callable[..., dict]
    frame_key: Callable[[str, object], str]
    announced: Callable[[dict, str, object], dict | None]
    mark_frame: Callable[..., dict]
    question_url: Callable[..., str]
    route_at_frame: Callable[..., dict]
    note_undeliverable: Callable[..., None]
    supervisor_sid: Callable[..., str]
    route_action: Callable[..., dict]
    dispatch: Callable[..., dict]
    clear_route_refusal: Callable[[dict], None]
    count_route_refusal: Callable[..., None]
    load_issue_sessions: Callable[[], dict]
    thread_key: Callable[[object], str]
    at_needs_answer: Callable[..., bool]
    fire_stall: Callable[..., dict]
    #: The source and the round's live set, read by the AT watchdog.
    source: object = None
    live: Callable[[], set] = frozenset
    issue_state: Callable[[object], str] = lambda issue: ""
    at_sid: Callable[[str], str] = lambda thread: ""
    question_answered: Callable[[str, object], bool] = lambda t, c: False


def on_at_verdict(ctx: AtContext, index: dict, thread: str, issue: int,
                  comment: dict, verdict: dict) -> tuple[str, str]:
    """Apply one ``[AT]`` verdict and route it.

    Four answers:

    * ``questions`` - a supervisor frame carrying ``question_url``. It is
      **not** an exception frame: a question is a normal stop on the path,
      and marking it as a failure teaches the reader to skip the failures;
    * ``ready``   - a supervisor frame saying the work can be dispatched;
    * ``blocked`` - the same frame with ``exception: true``;
    * unreadable (``""``) - **treated as blocked**, for the same reason as
      the PM side: an answer that arrived and was dropped is invisible.

    At most once per comment: the frame is written to ``release_frames``
    under ``at:<thread>:<cid>`` after it lands, so a re-read comment is
    silent while a *different* comment on the same thread still rings.

    This function reads and writes nothing in ``pm_verdicts``/``pm_stall``,
    and the QA/PM release gate never reads ``at_verdicts``. That is the J4
    property, and it is a property of the tables, not of the call order.
    """
    cid = int(comment["id"])
    state = str(verdict.get("state") or "")
    if not ctx.at_verified(thread, comment):
        ctx.store.log_event({
            "type": "at.unverified", "at": _now(), "thread": thread,
            "comment_id": cid, "consumers": ["doctor"],
            "detail": "the verdict did not name an at session key of this "
                      "thread"})
        ctx.pm_needs_person(index, thread, cid,
                            "at.verdict_unverified[user]",
                            "at verdict from unverified author")
        return "needs_person", "at verdict from unverified author"
    named = verdict.get("issue")
    if named is not None and int(named) != int(issue):
        ctx.store.log_event({
            "type": "at.verdict_wrong_issue", "at": _now(),
            "thread": thread, "comment_id": cid,
            "named_issue": int(named), "thread_issue": int(issue)})
        ctx.pm_needs_person(
            index, thread, cid, "at.verdict_wrong_issue[user]",
            f"verdict names issue #{int(named)} but thread is #{int(issue)}")
        return "needs_person", (f"verdict names issue #{int(named)} but "
                                f"thread is #{int(issue)}")
    if ctx.at_mode(issue) and state in ("ready", "questions"):
        try:
            packages = requirements.blocks(str(comment.get("body") or ""),
                                           requirements.PACKAGE_FENCE)
            if len(packages) != 1:
                raise requirements.RequirementError(
                    "AT READY/questions requires exactly one requirement fence")
            package = requirements.validate_package(packages[0])
            current = ctx.requirement_current(index, thread)
            if not current or current.get("source_comment_id") != cid \
                    or current.get("requirement_hash") != package["requirement_hash"]:
                raise requirements.RequirementError(
                    "AT verdict is not the current readable requirement revision")
            if state == "questions" and not package.get("open_questions"):
                raise requirements.RequirementError(
                    "questions verdict requires a non-empty open_questions list")
        except requirements.RequirementError as exc:
            ctx.pm_needs_person(index, thread, cid,
                                "at.requirement_invalid[user]", str(exc))
            return "needs_person", str(exc)
        verdict = dict(verdict)
        verdict.update(requirement_id=package["requirement_id"],
                       revision=package["revision"],
                       requirement_hash=package["requirement_hash"],
                       _requirement=package)
    ctx.record_verdict(index, thread, verdict, cid)
    if ctx.announced(index, thread, cid) is not None:
        ctx.store.log_event({
            "type": "route.supervisor_skipped", "at": _now(),
            "thread": thread, "comment_id": cid, "to": "supervisor",
            "reason": "this at verdict already rang",
            "announced_by": "at"})
        return "at_verdict", ""
    if state == "questions":
        kind, exception, reason = "at_question", False, ""
    elif state == "ready":
        kind, exception, reason = "at_ready", False, ""
    else:
        kind, exception = "at_blocked", True
        if not state:
            reason = (verdict.get("coords_error")
                      or "no unmarked at verdict; treated as blocked")
        else:
            reason = "at reports blocked"
    url = (ctx.question_url(thread, issue, cid, verdict)
           if state == "questions" else "")
    result = ctx.route_at_frame(index, thread, issue, comment, verdict,
                                exception=exception, kind=kind,
                                reason=reason, question_url=url)
    dispatched = bool(result.get("dispatched"))
    ok = bool(result.get("ok")) if dispatched else False
    if dispatched and ok:
        ctx.mark_frame(index, thread, cid, kind=kind)
    elif dispatched:
        ctx.note_undeliverable(
            index, thread, cid,
            "at frame was dispatched but the send was not confirmed; it "
            "may or may not have arrived - check before resending",
            issue=issue, to="supervisor",
            once_key=f"atuncertain:{thread}:{cid}")
    else:
        ctx.note_undeliverable(
            index, thread, cid,
            "at verdict could not be delivered: "
            f"{result.get('reason') or 'unknown'}",
            issue=issue, to="supervisor", once_key=f"at:{thread}:{cid}")
    return "at_verdict", ""


def route_at_frame(ctx: AtContext, index: dict, thread: str, issue: int,
                   comment: dict, verdict: dict, *, exception: bool,
                   kind: str, reason: str = "", question_url: str = "",
                   action_key: str = "", body_text: str = "") -> dict:
    """Send one AT frame on ``event.agent.supervisor``; at most once.

    Same order as :func:`super_agent.engine_parts.review_routes.route_review` -
    snapshot first, dispatch second - so a crash between them loses one send
    and never the decision. There is no retry pass for AT frames (the PM one is
    its own leg); a frame that could not be dispatched leaves a
    ``needs_person`` row through ``ctx.note_undeliverable``, which is what makes
    the loss readable instead of silent.
    """
    cid = int(comment["id"]) if comment.get("id") is not None else 0
    key = action_key or ctx.frame_key(thread, cid)
    base = action_id(key, "bus_inject", str(cid))
    frames = index.setdefault("at_frames", {})
    if not isinstance(frames, dict):
        frames = index["at_frames"] = {}
    record = at_ledger_mod.frame_record(
        frames.get(key), thread=thread, cid=cid, issue=issue,
        kind=kind, exception=exception, question_url=question_url,
        text=(body_text or frame_text_mod.at_frame_text(
            issue, cid, verdict, exception=exception, kind=kind,
            question_url=question_url)),
        action_id=base, now=_now())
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
            "engine.supervisor_keys resolve", issue=issue,
            to="supervisor", once_key=f"atsid:{key}")
        return {"dispatched": False, "reason": "no supervisor sid",
                "action_id": base}
    record["undeliverable"] = False
    payload = {"thread": thread, "issue": int(issue),
               "review_comment_id": cid, "kind": kind,
               "state": str(verdict.get("state") or ""),
               "exception": bool(exception), "reason": reason,
               "question_url": question_url,
               "sid": sid, "at": _now(), "text": record["text"]}
    result = ctx.dispatch(ctx.route_action(
        thread, issue, cid, payload, "event.agent.supervisor",
        target_role="supervisor", origin_role="at",
        assignment_id=key))
    record["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    record["refused"] = bool(result.get("refused"))
    record["action_id"] = result.get("action_id") or base
    # ISS-74 C(b): counted here as well. An AT frame has no *retry pass* of
    # its own, but a refused one leaves no attempt on record, so the next
    # round tries it again - a streak is exactly what that loop looks like
    # from outside, and it was invisible until this call existed.
    if result.get("dispatched"):
        ctx.clear_route_refusal(record)
    elif result.get("refused") is True:
        ctx.count_route_refusal(index, record, thread, cid, result)
    ctx.store.log_event({
        "type": "route.decided", "at": _now(), "thread": thread,
        "comment_id": cid, "to": "supervisor", "origin": "at",
        "kind": kind, "state": str(verdict.get("state") or ""),
        "exception": bool(exception),
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or "",
    })
    return result


def read_flow(source, issue: int) -> str:
    """One Issue's declared flow, or ``""`` when the source cannot say.

    A conflicting-labels ``FlowError`` answers ``standard``: a flow that cannot
    be read must not read as ``at``, because that would make the AT watchdog
    watch an Issue nobody opened a question for.
    """
    from .. import flow as flow_mod

    if not callable(getattr(source, "flow", None)):
        return ""
    try:
        return source.flow(issue)
    except flow_mod.FlowError:
        return flow_mod.STANDARD


def needs_answer(ctx: AtContext, index: dict, thread: str,
                 at_entry: dict) -> bool:
    """Is this AT registration still waiting for an answer?

    The six refusals live in :func:`engine_parts.watchdog.at_needs_answer`;
    what this adds is the engine-side reading of the flow (which is the
    source's own answer, not the config's) and the two ledger reads.
    """
    from .. import flow as flow_mod
    from .. import issuekey

    return watchdog_mod.at_needs_answer(
        issue=at_entry.get("issue"), thread=thread, at_entry=at_entry,
        flow_of=lambda issue: read_flow(ctx.source, issue),
        standard=flow_mod.STANDARD,
        live=ctx.live(), issue_state=ctx.issue_state, at_sid=ctx.at_sid,
        current=ctx.requirement_current(index, thread),
        verdict=at_ledger_mod.verdict(index, thread),
        question_answered=ctx.question_answered,
        split_key=issuekey.split_key)


def check_at_stall(ctx: AtContext, index: dict) -> int:
    """Ask once about a registered AT that stopped answering.

    **``at_stall_rounds`` defaults to 15, and that 15 is an independent
    value.** It is not derived from ``release_timeout_s`` and it is not
    copied from ``pm_stall_rounds``: the PM watchdog's number is chosen to
    sit inside the release budget, this one is the AT's own budget. Tune it
    by watching it fire, not by arithmetic on another role's setting.

    The ledger is ``index["at_stall"]`` and never ``pm_stall``. A PM that
    never answered and an AT that never spoke are two different silences
    over two different questions; sharing the counter would let one role's
    answer erase the other role's alarm (J4/J5). Nothing here reads
    ``pm_verdicts``, so a missing PM book cannot change this answer.

    "Registered" means an ``at`` entry in ``issue_sessions.json[thread]`` -
    a thread no AT was ever bound to is not watched, because a watchdog
    with nobody to watch fires on everything.

    Counting is by round; one frame per hold, and a new hold (leaving and
    re-entering the register) is a new notice through ``at_stall_seq``.
    """
    engine_cfg = ctx.cfg.get("engine") or {}
    try:
        limit = int(engine_cfg.get("at_stall_rounds") or 15)
    except (TypeError, ValueError):
        limit = 15
    if limit <= 0:
        return 0
    stall = watchdog_mod.table(index, "at_stall")
    registered = watchdog_mod.at_registered(
        ctx.load_issue_sessions(), ctx.thread_key,
        needs_answer=lambda t, e: ctx.at_needs_answer(index, t, e))
    for thread in list(stall):
        if thread not in registered:
            watchdog_mod.bump_hold_seq(index, "at_stall_seq", thread)
            stall.pop(thread, None)
    fired = 0
    for thread, at_entry in sorted(registered.items()):
        entry = watchdog_mod.round_count(stall.get(thread), thread, _now())
        stall[thread] = entry
        if not watchdog_mod.due(entry, limit):
            continue
        issue = at_entry.get("issue") or retry_mod.issue_of(index, thread)
        if issue is None:
            # The binding records a session, not a number. The thread key
            # carries it, and ``issue: 0`` would fail the project allowlist
            # - a watchdog whose notice is always refused looks exactly
            # like a watchdog that never fired.
            _repo, parsed = issuekey.split_key(thread)
            issue = parsed
        seq = watchdog_mod.hold_seq(index, "at_stall_seq", thread)
        stall[thread] = ctx.fire_stall(
            index, thread, issue=issue, comment_id=0, seq=seq,
            table="at_stall_seq", entry=entry, kind="at", assignment="",
            body_text=f"【AT 停摆】{thread} {entry['rounds']} 轮无 AT 结论",
            row_reason="at.stall[user]",
            row_detail=f"{entry['rounds']} 轮无 AT 结论")
        fired += 1
    return fired
