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


#: The two envelopes whose whole purpose is a wake. Everything else in
#: ``envelope_actions.WAKE_TYPES`` already had a route before #165 - a delivery
#: rings through the assignment path, a review through ``_route_review``, a
#: verdict through ``_on_pm_verdict`` - and re-sending them here would ring the
#: PM twice for one comment (measured: one AT question produced two payloads).
SIGNAL_TYPES = frozenset({"supervisor_reject", "supervisor_close"})


def signal(env: dict) -> str:
    """The envelope type that asks for a wake, or ``""`` for every other one.

    ``supervisor_dispatch``/``pm_dispatch`` are deliberately absent: a dispatch
    is carried by its own comment and the receipt sentinel, and waking a PM for
    a message it wrote (or will read) is the message storm being avoided.
    """
    kind = str((env or {}).get("type") or "")
    return kind if kind in SIGNAL_TYPES else ""


def named_recipient(engine, five: dict) -> str:
    """The session id the title's ``notify`` segment names, or ``""``.

    The supervisor **wrote down** who should hear the return, so that name is
    tried first. A name that resolves to no session answers ``""`` - "the
    title named somebody and they are gone" is a different fact from "nobody
    was named", and the caller's log line keeps the two apart.
    """
    key = str((five or {}).get("notify") or "").strip()
    if not key:
        return ""
    data, problem = engine._session_map()
    if problem:
        return ""
    entry = data.get(key) or {}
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
    """Send the PM one frame for a supervisor signal. Returns the triage state.

    The frame goes on ``event.agent.project_pm`` because that is the SR → PM
    direction; the recipient is the title's ``notify`` key when it still
    resolves, else the project's PM (``_pm_target``, the resolver
    ``_route_review`` also uses). No PM and no named session is a **person's**
    problem, so it writes a ``needs_person`` row instead of failing quietly.
    """
    kind = signal(env)
    if not kind:
        return ""
    cid = int(comment.get("id") or 0)
    five = markers.parse_five(str(comment.get("body") or "")) or {}
    key = f"sup_signal:{thread}:{cid}"
    base = action_id(key, "bus_inject", str(cid))
    if engine.store.action_attempted(base) > 0:
        return "tracked"

    sid = named_recipient(engine, five)
    target = engine._pm_target(thread, issue)
    project = str(target.get("project") or "")
    if not sid:
        sid = str(target.get("pm_sid") or "")
    if is_supervisor_sid(engine, sid):
        # The only reader would be the author. One event, no frame - the same
        # answer #140 gave a supervisor's own ``告警``.
        engine.store.log_event({
            "type": "route.supervisor_signal_self", "at": _now(),
            "thread": thread, "comment_id": cid, "kind": kind,
            "detail": "the resolved recipient is the supervisor itself"})
        return "tracked"
    text = _signal_text(issue, cid, kind, str(five.get("who") or ""))
    if not sid:
        _undeliverable(engine, index, thread, cid,
                       "主管退回没有可投递的 PM：首行 notify 段解析不到会话，"
                       "项目也没有 PM 绑定")
        engine.store.log_event({
            "type": "route.supervisor_signal", "at": _now(), "thread": thread,
            "comment_id": cid, "kind": kind, "dispatched": False,
            "reason": "no project pm session resolved"})
        return "tracked"

    payload = {"thread": thread, "issue": int(issue), "review_comment_id": cid,
               "verdict": "退回" if kind == "supervisor_reject" else "收口",
               "signal": kind, "project": project, "sid": sid, "pm_sid": sid,
               "text": text, "exception": True, "at": _now()}
    result = engine._dispatch(engine._route_action(
        thread, issue, cid, payload, "event.agent.project_pm",
        target_role=str(target.get("target_role") or "pm"),
        origin_role="supervisor", assignment_id=key))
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


def _undeliverable(engine, index: dict, thread: str, cid: int,
                   detail: str) -> None:
    """One ``needs_person`` row, deduped per ``(thread, cid, reason)``.

    Its own reason, not ``route.supervisor_undeliverable``: that row means
    "nobody could tell the supervisor", and folding a **PM**-side miss into it
    would make the two different silences read the same on the brief.
    """
    engine._append_needs_person(index, thread, {
        "comment_id": int(cid), "at": _now(),
        "reason": "route.supervisor_signal_undeliverable[user]",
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


__all__ = ["is_supervisor_sid", "log_path", "named_recipient",
           "record_mismatch", "signal", "wake"]
