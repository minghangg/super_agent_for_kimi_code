"""A supervisor's own ``退回``/``收口`` must wake the PM (#165 §1 判据 5).

Before #165 the wake chain broke here: ``parse_review`` requires a QA session
key, which is correct (``完工`` is also every worker's "I finished"), but
``envelope.legacy_map`` reused that parser, so a supervisor's ``退回`` became
``envelope.unknown`` and no frame was built.

**Direction is the whole point (round 2, QA cid 7295283411 P0-1).** The first
version called ``_route_pm_frame``, whose docstring says "send one PM frame on
``event.agent.supervisor``" and which resolves ``_supervisor_sid`` - that is
PM → SR. A supervisor's return is the opposite direction: **SR → PM**. Reusing
the PM→SR sender made the frame ring the very session that wrote the message,
which is the loop ``_escalation_from_supervisor`` exists to prevent. This module
mirrors ``_route_review``'s shape instead: resolve the **PM**, dispatch on
``event.agent.project_pm``, and record the attempt under its own key.

Two responsibilities, both triggered from the one place that already sees every
triaged comment (``triage_batch``) and both kept out of ``engine.py`` so the
wake rule is readable on its own:

* :func:`wake` - a ``supervisor_reject``/``supervisor_close`` envelope sends one
  PM frame, with the same at-most-once attempt counter every other route uses;
* :func:`record_mismatch` - the envelope was not built although the table says
  it should have been. One line in ``envelope_unknown.log``, deduped by
  ``do + role``, and a counter the front page reads (#165 §3).

Nothing here imports the engine: the caller passes it in, which keeps the
module testable with a stand-in and keeps the dependency direction one way.
"""
from __future__ import annotations

from datetime import datetime

from .. import envelope_actions as actions
from .. import envelope_unknown as unknown_log
from .. import issuekey, markers
from ..store import action_id


def _now() -> str:
    """Local time, matching ``decide_watch._date_of`` (round 2, QA P1).

    The log's ``at`` and the counter's day must agree, or a row written at 00:30
    local (16:30 UTC the day before) never matches today's ``YYYY-MM-DD`` prefix.
    ``decide_watch`` stamps every other counter in local time; writing UTC here
    made this one counter the odd one out.
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_path(engine):
    """``<store.root>/envelope_unknown.log`` - beside ``events.jsonl``.

    Not ``monitor.log``: that is the supervisor's patrol log, and a patrol that
    has to skip these lines is a patrol reading noise (#165 §3 第三步).
    """
    return engine.store.root / unknown_log.LOG_NAME


#: The two envelopes whose whole purpose is a wake. Every other type already
#: had a route before #165 - a delivery rings through the assignment path, a
#: review through ``_route_review``, a verdict through ``_on_pm_verdict`` - and
#: re-sending them here would ring the PM twice for one comment (measured: one
#: AT question produced two payloads).
SIGNAL_TYPES = frozenset({"supervisor_reject", "supervisor_close"})


def signal(env: dict) -> str:
    """The envelope type that asks for a wake, or ``""`` for every other one.

    ``supervisor_dispatch``/``pm_dispatch`` are deliberately absent: a dispatch
    is carried by its own comment and the receipt sentinel, and waking a PM for
    a message it wrote (or will read) is the message storm being avoided.
    """
    kind = str((env or {}).get("type") or "")
    return kind if kind in SIGNAL_TYPES else ""


def verified_sender(engine, comment: dict) -> str:
    """The key this comment **proved** it wrote under, or ``""`` when it proved nothing.

    Round 5 (QA cid 7297123307). This answers one question twice on purpose:
    *may this wake the PM* and *who signs the frame*. Round 4 answered the first
    from ``comment["session_key"]`` and the second from the title's ``who``, so a
    frame could be signed with a name its author typed - a session that does not
    exist, or a different supervisor. A title is text; only the token is a claim.

    Returning the key rather than ``True`` is the fix: the caller cannot sign a
    frame with anything but the name that passed :func:`_authored_by`.
    """
    claimed = str(comment.get("session_key") or "").strip()
    if not claimed:
        return ""
    return claimed if _authored_by(engine, claimed) else ""


def sender_verified(engine, comment: dict) -> bool:
    """Is the **author** the supervisor session, judged the way 告警 is?

    SR final arbitration cid 7296649746 边界 1. Round 3 asked
    ``keys_from_map(data, "supervisor")``, which requires a 8-32 char random
    tail. The default deployment (``config_defaults.py``: ``supervisor_keys:
    ["supervisor"]``) has a bare ``supervisor`` key, so on that machine the same
    comment was **self-authored** for ``告警`` and **forged** for ``退回`` - two
    opposite answers from one engine, and the real author was recorded as a
    forgery.

    The comparison is therefore ``_escalation_from_supervisor``'s
    (``session_keys.authored_by``): does ``session_key`` resolve to the
    supervisor's sid? No tail requirement, because the tail guards *guessable
    key names*, and a name is not what this check reads - it reads what that
    name resolves to.

    **One deliberate difference from that reference.** ``authored_by`` is fed
    ``comment["session_key"]`` only; the body is never used as a fallback. The
    escalation rule falls back to ``[who]`` in the first line because a missed
    escalation costs a stalled issue, but here the first line is exactly the
    forgery surface: ``[supervisor-…]-[退回]-…`` typed by a worker would certify
    itself. No key claimed ⇒ not verified.
    """
    return bool(verified_sender(engine, comment))


def _authored_by(engine, claimed: str) -> bool:
    """Does ``claimed`` resolve to this engine's supervisor sid?

    The rule lives in :func:`session_keys.authored_by`; the map comes from the
    engine (``_session_map``), which answers ``(data, problem)`` - an unreadable
    map is "cannot tell", and "cannot tell" must not become "trust anyone".
    """
    from . import session_keys as session_key_mod

    sid = str(engine._supervisor_sid() or "")
    if not sid:
        return False
    data, problem = engine._session_map()
    if problem:
        return False
    return session_key_mod.authored_by(data, claimed, sid)


def scoped_recipient(engine, thread: str, issue: int, five: dict) -> tuple:
    """``(state, sid, detail)`` for the PM this message may be delivered to.

    Round 3, 边界 2. The title's ``notify`` segment is a **request**, not a
    grant: before this it was looked up in ``sessions.json`` and used as-is, so
    ``[supervisor-…]-[退回]-[pm-other-…]-…`` delivered into a different
    project's PM.

    The rule is the SR's, and it is deliberately strict: a name that is not one
    of *this thread's* PM keys (``_pm_session_keys`` - the list built from the
    thread binding plus the ``scoped_by`` + random-tail rotation fallback) is
    **refused**, not redirected. Redirecting would still deliver a message
    addressed to somebody else, and "the supervisor named a key that is not
    this thread's PM" is itself the thing a person has to look at.

    **"Should this be sent at all" is not this function's question.** ``No
    Notify`` is answered by ``markers.wants_notify`` in :func:`wake`, one step
    earlier: keeping the decision there means this function only ever answers
    "to whom", and a caller cannot forget the rule by asking a narrower
    question here.

    ``state`` is ``"ok"`` (deliverable), ``"refused"`` (named a foreign key) or
    ``"none"`` (this thread has no PM at all).
    """
    keys = engine._pm_session_keys(thread)
    named = str((five or {}).get("notify") or "").strip()
    if named:
        if named not in keys:
            return "refused", "", f"首行 notify 段 {named!r} 不是本线程的 PM 键"
        sid = named_sid(engine, named)
        if not sid:
            return "refused", "", f"首行 notify 段 {named!r} 在本机解析不到会话"
        return "ok", sid, ""
    target = engine._pm_target(thread, issue)
    sid = str(target.get("pm_sid") or "")
    if not sid:
        return "none", "", "本线程没有 PM 绑定，首行 notify 段也没点名"
    return "ok", sid, ""


def named_sid(engine, key: str) -> str:
    """The session id a key name maps to, or ``""`` when the map says nothing."""
    data, problem = engine._session_map()
    if problem:
        return ""
    entry = data.get(str(key or "").strip()) or {}
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("id") or entry.get("session") or "")


def is_supervisor_sid(engine, sid: str) -> bool:
    """Is ``sid`` the supervisor itself?

    Sending a supervisor's own return back to it is the loop #140 closed for
    ``告警``: the request is already on the issue, written by the session the
    wake would reach. Compared against the resolved supervisor id, never
    against a name prefix - a renamed key must not slip past the check.
    """
    sid = str(sid or "").strip()
    if not sid:
        return False
    return sid == str(engine._supervisor_sid() or "").strip()


def wake(engine, index: dict, thread: str, issue: int, comment: dict,
         env: dict) -> str:
    """Send this thread's PM one frame for a supervisor signal.

    Three gates, in the order the cheapest answer comes first:

    1. **type** - only ``supervisor_reject``/``supervisor_close`` ask for a wake;
    2. **author** (:func:`sender_verified`) - the comment must name a session
       that resolves to the supervisor's sid. A title is text anyone can type,
       so the title is never read for identity **nor for the signature**: the
       frame is signed with :func:`verified_sender`'s answer, the one name that
       passed the gate (round 5, QA cid 7297123307);
    3. **recipient** (:func:`scoped_recipient`) - a named key must be one of
       *this thread's* PM keys, or the message is **refused**, not redirected;
       an unnamed message goes to the thread's PM, and nobody at all is a
       person's problem.

    A forged title leaves ``route.supervisor_signal_forged`` and **no frame**;
    a foreign recipient leaves ``route.supervisor_signal_recipient_refused``
    and a ``needs_person`` row. Both are named events, because "the PM was
    never woken" must never look like "there was nothing to send".
    """
    kind = signal(env)
    if not kind:
        return ""
    cid = int(comment.get("id") or 0)
    five = markers.parse_five(str(comment.get("body") or "")) or {}
    key = f"sup_signal:{thread}:{cid}"
    if engine.store.action_attempted(action_id(key, "bus_inject", str(cid))) > 0:
        return "tracked"

    sender = verified_sender(engine, comment)
    if not sender:
        # 边界 1. The whitelist already answered "not attributable"
        # (``from_role=''``); the envelope must not carry a supervisor type on
        # a voice nobody can attribute. This is the same refusal
        # ``_pm_verified`` gives an unverified ``[PM]`` verdict.
        engine.store.log_event({
            "type": "route.supervisor_signal_forged", "at": _now(),
            "thread": thread, "comment_id": cid, "kind": kind,
            "detail": "the comment does not name a live supervisor key of this "
                      "machine; title-only claim refused"})
        return "tracked"

    if not markers.wants_notify(five):
        # ``No Notify`` says "tell nobody", and it means it: zero frames **and
        # no row**. Falling through would either ring the session the title
        # asked not to ring, or file 「某主管点名了错误的会话」 for a deliberate
        # silence - writing 「没有」 as 「出错」 (SR cid 7296649746 边界 2).
        engine.store.log_event({
            "type": "route.supervisor_signal_silent", "at": _now(),
            "thread": thread, "comment_id": cid, "kind": kind,
            "detail": "首行要求不通知（No Notify / 静默动作）"})
        return "tracked"
    state, sid, detail = scoped_recipient(engine, thread, issue, five)
    if state == "refused":
        # 边界 2: a foreign recipient is refused, never quietly redirected.
        engine.store.log_event({
            "type": "route.supervisor_signal_recipient_refused", "at": _now(),
            "thread": thread, "comment_id": cid, "kind": kind,
            "requested": str(five.get("notify") or ""), "detail": detail})
        _undeliverable(engine, index, thread, cid,
                       f"主管{kind}被拒：{detail}", suffix="recipient")
        return "tracked"
    if is_supervisor_sid(engine, sid):
        # The only reader would be the author: the loop #140 closed for ``告警``.
        engine.store.log_event({
            "type": "route.supervisor_signal_self", "at": _now(),
            "thread": thread, "comment_id": cid, "kind": kind,
            "detail": "the resolved recipient is the supervisor itself"})
        return "tracked"
    text = _signal_text(issue, cid, kind, sender)
    if not sid:
        _undeliverable(engine, index, thread, cid,
                       f"主管{kind}没有可投递的 PM：{detail}")
        engine.store.log_event({
            "type": "route.supervisor_signal", "at": _now(), "thread": thread,
            "comment_id": cid, "kind": kind, "dispatched": False,
            "reason": "no project pm session resolved"})
        return "tracked"

    payload = {"thread": thread, "issue": int(issue), "review_comment_id": cid,
               "verdict": "退回" if kind == "supervisor_reject" else "收口",
               "signal": kind, "sid": sid, "pm_sid": sid,
               "text": text, "exception": True, "at": _now()}
    result = engine._dispatch(engine._route_action(
        thread, issue, cid, payload, "event.agent.project_pm",
        target_role="pm", origin_role="supervisor", assignment_id=key))
    engine.store.log_event({
        "type": "route.supervisor_signal", "at": _now(), "thread": thread,
        "comment_id": cid, "kind": kind, "sid": sid,
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": str(result.get("reason") or "")})
    if not result.get("dispatched"):
        _undeliverable(engine, index, thread, cid,
                       f"主管{payload['verdict']}未能投递给 PM："
                       f"{result.get('reason') or 'unknown'}")
    return "tracked"


def _undeliverable(engine, index: dict, thread: str, cid: int, detail: str,
                   *, suffix: str = "undeliverable") -> None:
    """One ``needs_person`` row, deduped per ``(thread, cid, reason)``.

    Its own reason, not ``route.supervisor_undeliverable``: that row means
    "nobody could tell the supervisor", and folding a **PM**-side miss into it
    would make the two different silences read the same on the brief.

    ``suffix`` separates "there was no recipient" from "the recipient was
    refused": the first is a deployment gap, the second is somebody naming the
    wrong session, and one queue entry for both would hide which happened.
    """
    engine._append_needs_person(index, thread, {
        "comment_id": int(cid), "at": _now(),
        "reason": f"route.supervisor_signal_{suffix}[user]",
        "detail": detail})


def _signal_text(issue, cid, kind: str, who: str) -> str:
    """The one line a PM reads; wording lives in ``frame_text``."""
    from . import frame_text as frame_text_mod

    return frame_text_mod.supervisor_signal_text(issue, cid, kind, who=who)


def record_mismatch(engine, env: dict, thread: str, comment: dict,
                    state: str) -> None:
    """Record a mismatch that the coverage table calls a defect.

    Three outcomes and no fourth, matching #165 §3's table:

    * the envelope carries a declared "no envelope by design" answer - silent;
    * a declared type the engine then dropped (``state == "logged"`` and the
      type was cleared) - loud, every time;
    * a forbidden action or an unregistered one - loud once per ``do + role``.

    Nothing is inferred from wording: the action and the role come from the
    five-part title's own segments, which is what the coverage table is keyed
    by.
    """
    if str(env.get("type") or ""):
        return
    if str(env.get("declared_kind") or "") == actions.NOT_NEEDED:
        return
    five = markers.parse_five(str(comment.get("body") or ""))
    if five is None:
        return
    repo, issue = issuekey.split_key(thread)
    row = unknown_log.row(
        at=_now(), repo=repo, issue=issue if issue is not None else 0,
        cid=int(comment.get("id") or 0), who=five["who"], action=five["do"])
    path = log_path(engine)
    if not unknown_log.should_record(path, row):
        return
    problem = unknown_log.append(path, row)
    engine.store.log_event({
        "type": "envelope.mismatch", "at": row["at"], "thread": thread,
        "comment_id": row["cid"], "do": row["do"], "who_role": row["who_role"],
        "expected_type": row["expected_type"], "kind": row["kind"],
        "level": "warn", "consumers": ["doctor"],
        "reason": problem or row["reason"],
    })


__all__ = ["is_supervisor_sid", "log_path", "named_sid", "record_mismatch",
           "scoped_recipient", "sender_verified", "signal", "verified_sender",
           "wake"]
