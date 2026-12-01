"""Rotation handoffs must reach a session: ``交接要求`` / ``交接就绪`` / ``交接完成`` (#174).

The defect this module fixes: ``rotation.md`` §6.1 step 4 says the engine sends a
frame for a rotation comment ("这就是摘掉 hold 的目的"), and the coverage table
said ``not_needed`` for all three actions - so a real rotation comment produced
``envelope.none`` and nobody was told. The supervisor learned about a finished
handoff from the user, which is the polling shape ``session_contract.md`` §5
forbids.

Why this is not ``supervisor_signal``: that module answers "does the **PM** of
this thread need to know", and its recipient is resolved from the thread
binding. A rotation talks to a **named** session on either side of the handoff -
the supervisor orders, the outgoing assistant reports, the new one announces -
so the recipient is the title's ``notify`` segment, resolved by name.

Three gates, the same three every other route applies:

1. **type** - only the three rotation envelopes;
2. **author** - the comment must name a session key that resolves to a live
   session. The title is text anyone can type; a frame signed with it would
   label itself with a name its author chose;
3. **recipient** - the named key must exist, and must not be the author
   (ringing the writer is the loop #140 closed for ``告警``).

``No Notify`` is answered before all three: it is a decision, not a defect, and
leaves no row (``markers.wants_notify`` owns that rule everywhere).
"""
from __future__ import annotations

from datetime import datetime

from .. import markers, sessionkeys
from ..envelope_actions import ROTATION_TYPES
from ..store import action_id

# ``ROTATION_TYPES`` is **imported, never re-declared** (#174 r3, QA cid
# 7317975667 P1, SR 落点更正 cid 7318355789): round 2 spelled the same frozenset
# here and in ``envelope_actions``, each comment promising they agreed, nothing
# asserting it. A drift silenced every rotation frame with zero log lines.

#: ``kind`` written into the frame, so a reader can tell a handoff order from a
#: handoff report without opening the comment.
_KIND = {"rotation_request": "交接要求", "rotation_ready": "交接就绪",
         "rotation_done": "交接完成"}


def _now() -> str:
    """Local time, matching ``supervisor_signal._now`` (the log is read by day)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def rotation_kind(env: dict) -> str:
    """The rotation envelope type this message carries, or ``""``."""
    kind = str((env or {}).get("type") or "")
    return kind if kind in ROTATION_TYPES else ""


def named_sid(engine, key: str) -> str:
    """The session id a key name maps to, or ``""`` when the map says nothing."""
    data, problem = engine._session_map()
    if problem:
        return ""
    entry = data.get(str(key or "").strip()) or {}
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("id") or entry.get("session") or "")


def author(engine, comment: dict) -> tuple[str, str]:
    """``(key, sid)`` the comment proved it wrote under; both empty when it proved nothing.

    The key comes from ``<!-- session: … -->`` and never from the body's text.
    It has to resolve to a live session: an unknown name is a claim about a
    session that does not exist, and signing a frame with it would put a
    plausible-looking name on a message nobody can trace back.
    """
    claimed = str(comment.get("session_key") or "").strip()
    if not claimed:
        return "", ""
    sid = named_sid(engine, claimed)
    return (claimed, sid) if sid else ("", "")


def recipient(engine, five: dict) -> tuple[str, str, str]:
    """``(state, key, sid)`` for the session the title names.

    ``state`` is ``"ok"``, ``"none"`` (the segment names nobody) or
    ``"unresolved"`` (a name that is not a live session). The two failures are
    kept apart because they need different repairs: a missing name is a writer's
    habit, an unresolved one is a rotation that forgot ``sessions_ledger set``.
    """
    named = str((five or {}).get("notify") or "").strip()
    if not named:
        return "none", "", ""
    sid = named_sid(engine, named)
    if not sid:
        return "unresolved", named, ""
    return "ok", named, sid


def wake(engine, index: dict, thread: str, issue: int, comment: dict,
         env: dict) -> str:
    """Send this rotation comment's one frame. Returns ``"tracked"`` or ``""``.

    At most once per comment: the attempt counter is the same ledger every other
    route uses, so a round that re-reads the batch cannot ring twice.
    """
    kind = rotation_kind(env)
    if not kind:
        return ""
    cid = int(comment.get("id") or 0)
    five = markers.parse_five(str(comment.get("body") or "")) or {}
    key = f"rotation:{thread}:{cid}"
    if engine.store.action_attempted(action_id(key, "bus_inject", str(cid))) > 0:
        return "tracked"

    def note(state: str, **extra) -> None:
        engine.store.log_event({"type": "route.rotation_frame", "at": _now(),
                                "thread": thread, "comment_id": cid,
                                "kind": kind, "state": state, **extra})

    if not markers.wants_notify(five):
        # ``No Notify`` means tell nobody, and it writes no row: a deliberate
        # silence is not a defect (SR cid 7296649746 边界 2).
        note("silent")
        return "tracked"

    who, who_sid = author(engine, comment)
    if not who:
        note("forged", detail="the comment names no live session key")
        return "tracked"

    state, named, sid = recipient(engine, five)
    if state == "none":
        note("no_recipient")
        _person(engine, index, thread, cid,
                "rotation 帧没有收件人：首行 notify 段为空")
        return "tracked"
    if state == "unresolved":
        note("unresolved", requested=named)
        _person(engine, index, thread, cid,
                f"rotation 帧的收件人 {named!r} 解析不到会话（换了键没登记？）")
        return "tracked"
    if sid == who_sid:
        note("self", requested=named)
        return "tracked"

    # The roles are read from the keys, never guessed. Round 1 fell back to
    # ``"supervisor"`` for a recipient key whose prefix it could not read, which
    # would record a frame as SR → X and hide the ``qa_to_worker`` gate behind a
    # name the engine never verified (QA cid 7316251721 另记). An unreadable
    # prefix keeps ``""`` - "cannot tell" - and the frame still goes out, because
    # a missing role label must not cost a rotation its notification.
    target_role = sessionkeys.exact_role(named)
    origin_role = sessionkeys.exact_role(who)
    if not target_role:
        note("unnamed_role", requested=named, sid=sid)
    text = _text(issue, cid, kind, who)
    payload = {"thread": thread, "issue": int(issue), "review_comment_id": cid,
               "kind": kind, "signal": kind, "sid": sid, "at": _now(),
               "text": text, "exception": False}
    result = engine._dispatch(engine._route_action(
        thread, issue, cid, payload, "event.agent.supervisor",
        target_role=target_role, origin_role=origin_role,
        assignment_id=key))
    dispatched = bool(result.get("dispatched"))
    note("dispatched" if dispatched else "refused", requested=named, sid=sid,
         reason=str(result.get("reason") or ""))
    if not dispatched:
        _person(engine, index, thread, cid,
                f"rotation 帧未能投递给 {named!r}："
                f"{result.get('reason') or 'unknown'}")
    return "tracked"


def _person(engine, index: dict, thread: str, cid: int, detail: str) -> None:
    """One person-facing row, deduped per ``(thread, cid, reason)`` by the host."""
    engine._append_needs_person(index, thread, {
        "comment_id": int(cid), "at": _now(),
        "reason": "route.rotation_undeliverable[user]", "detail": detail})


def _text(issue, cid, kind: str, who: str) -> str:
    """The one line the recipient reads; wording lives in ``frame_text``."""
    from . import frame_text as frame_text_mod

    return frame_text_mod.rotation_text(issue, cid, _KIND.get(kind, kind),
                                        who=who)


__all__ = ["ROTATION_TYPES", "author", "named_sid", "recipient", "rotation_kind",
           "wake"]
