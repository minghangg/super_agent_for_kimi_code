"""Route long-lived-role delivery reports to the supervisor.

Input: parsed comments/markers and an explicit :class:`AssistantContext`.
Output: records in ``index["assistant_frames"]`` and one dispatch per attempt.
Failure: undeliverable reports produce a person row keyed by the current reason.
Worker and QA deliveries are excluded because their Assignments already notify
the correct reader. The engine owns dispatch; this module owns the separate
assistant ledger and its retry pass, never the PM/release ledgers.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..store import action_id

#: Delivery markers that mean "a long-lived role reported, nobody else carries
#: it". Derived from ``role_config.DEFAULT_DELIVERY`` minus the two roles that
#: do have their own reader: ``WK`` (a worker delivery belongs to an Assignment)
#: and ``QA`` (a QA verdict belongs to the PM).
#:
#: **Two spellings per role, and the difference is measured, not cosmetic**: the
#: five-part title (``[scout-abc]-[完工]-…``) yields the role name upper-cased
#: (``SCOUT``), while the old marker (``[SC:scout-abc]``) yields the delivery
#: prefix (``SC``). A set holding only one of them silently stops hearing the
#: older comments - the same 3,000-comment compatibility the parser keeps.
LONG_LIVED_MARKERS = frozenset({
    "SC", "SCOUT", "ST", "STEWARD", "AU", "AUDITOR",
    "RV", "REVIEWER", "PL", "PLANNER", "AT", "ANALYST",
})

#: The index table these frames live in. One table, one reader
#: (:func:`candidates`), one writer (:func:`route`). Never ``pm_frames``.
TABLE = "assistant_frames"


@dataclass(frozen=True)
class AssistantContext:
    """The public Store and call-time dispatch/person-notice seams."""

    store: object
    dispatch: Callable[[dict], dict]
    note_undeliverable: Callable[..., None]
    now: Callable[[], str]


def is_long_lived(marker: str) -> bool:
    """Does this delivery marker name a role whose report only the SR can act on?"""
    return str(marker or "").upper() in LONG_LIVED_MARKERS


def delivery_text(issue, marker: str, name: str, cid) -> str:
    """The one line the supervisor reads for such a report."""
    marker, name = str(marker or "?"), str(name or "?")
    return f"【交付】#{int(issue)} {marker} 完工（{name}，cid {cid!r}）"


def undeliverable_detail(marker: str, reason) -> str:
    """The line a person reads when this frame could not be sent.

    One builder for both writers - the first attempt (:func:`route`) and every
    retry (:func:`settle`). Two copies would let the first write "dispatch
    disabled" and the retry write the same reason in different words, which the
    ``needs_person`` dedupe keys on ``detail``: the person would then read two
    rows saying the same thing, or one row saying the wrong thing.
    """
    return f"{marker or ''} 完工评论无法通知 supervisor：{reason or 'unknown'}"


def undeliverable_key(key: str, reason) -> str:
    """One notice per (frame, reason): a new reason is news, the same one is not.

    The reason is part of the key because the *row* is deduped by detail while
    the **event** is deduped by this key. Without it, a frame first refused for
    ``dispatch disabled`` and later for ``not allowlisted`` logged only the
    first, and the person-facing row kept the stale explanation.
    """
    return f"asst:{key}:{reason or 'unknown'}"


def frame_key(thread: str, cid) -> str:
    """``assistant_delivery:<thread>:<cid>`` - the key inside :data:`TABLE`."""
    return f"assistant_delivery:{thread}:{cid}"


def _table(index: dict) -> dict:
    rows = index.get(TABLE)
    if not isinstance(rows, dict):
        rows = index[TABLE] = {}
    return rows


def route(ctx: AssistantContext, index: dict, thread: str, issue: int,
          comment: dict, delivery: dict) -> dict:
    """Tell the supervisor a long-lived role delivered; at most once.

    The decision is recorded **before** the dispatch and whether or not it lands:
    a record that only existed after a successful send would be re-created by the
    retry pass as a new decision, and "did this report ring" would depend on the
    network.

    At-most-once is the **attempt counter**, not the record's presence: the
    recovery read re-reads the window on purpose, so a comment this engine
    already answered arrives again with the same id. Measured (#169): without
    this gate the frame was sent twice on the third round.
    """
    now = ctx.now()
    cid = int(comment["id"])
    marker = str(delivery.get("marker") or "")
    name = str(delivery.get("name") or "")
    key = frame_key(thread, cid)
    base = action_id(key, "bus_inject", str(cid))
    text = delivery_text(issue, marker, name, cid)
    frames = _table(index)
    record = frames.get(key)
    record = dict(record) if isinstance(record, dict) else {
        "thread": thread, "comment_id": cid, "at": now}
    record.update({"issue": int(issue), "text": text, "marker": marker,
                   "name": name, "action_id": base})
    frames[key] = record
    if ctx.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    result = ctx.dispatch(action(thread, issue, cid, key, text, marker,
                                 name, now))
    ctx.store.log_event({
        "type": "route.decided", "at": now, "thread": thread,
        "comment_id": cid, "to": "supervisor", "origin": "assistant",
        "kind": "assistant_delivery", "marker": marker,
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or "",
    })
    return settle(ctx, index, key=key, record=record, result=result,
                  thread=thread, cid=cid, issue=issue)


def settle(ctx: AssistantContext, index: dict, *, key: str, record: dict,
           result: dict, thread: str, cid, issue) -> dict:
    """Write one dispatch outcome: the record, and a row for a person.

    **This is the one place the outcome becomes readable**, and both writers
    call it - the first attempt (:func:`route`) and every retry (engine
    ``_retry_assistant_frames``). It exists because the retry path used to write
    only ``ok``/``refused``: the frame stopped being re-sent (that half was
    fixed in #169 round 3), but nobody learned the reason had changed. Measured
    on #169 round 4 - the record said ``not allowlisted`` while ``needs_person``
    still read ``dispatch disabled``, and nothing was ever written again.

    ``once_key`` carries the reason, so the *event* is one per (frame, reason).
    The ``needs_person`` row is deduped by ``detail`` on its own, which is what
    lets a changed reason add a row while the old one stays as history.
    """
    record["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    record["refused"] = bool(result.get("refused"))
    if result.get("dispatched"):
        return result
    ctx.note_undeliverable(
        index, thread, cid,
        undeliverable_detail(record.get("marker"), result.get("reason")),
        issue=issue, to="supervisor",
        once_key=undeliverable_key(key, result.get("reason")))
    return result


def action(thread: str, issue: int, cid, key: str, text: str, marker: str,
            name: str, now: str) -> dict:
    """The dispatch record. One builder, so a re-send cannot drift from the first."""
    return {"kind": "bus_inject", "event": "event.agent.supervisor",
            "issue": int(issue), "thread": thread, "input_ref": cid,
            "assignment_id": key, "origin_role": "engine",
            "target_role": "supervisor",
            "payload": {"thread": thread, "issue": int(issue),
                        "review_comment_id": cid, "kind": "assistant_delivery",
                        "marker": marker, "name": name, "at": now,
                        "text": text}}


def candidates(index: dict, *, attempted) -> list[dict]:
    """Records a refused or suppressed dispatch never sent, oldest first.

    The same three questions the other retry passes ask, and the same answers:
    a record that landed is skipped, a **refusal** is a decision (the allowlist
    said no before the attempt, so no counter exists - re-asking produces the
    same no), and an attempt that exists is never repeated. Nothing is guessed:
    a record with no stored text is skipped rather than rebuilt, because the
    line a person reads must be the line that was decided on.
    """
    out = []
    rows = index.get(TABLE)
    if not isinstance(rows, dict):
        return out
    for key, record in sorted(rows.items()):
        if not isinstance(record, dict) or record.get("ok"):
            continue
        if record.get("refused"):
            continue
        text = str(record.get("text") or "")
        base = str(record.get("action_id") or "")
        cid = record.get("comment_id")
        if not text or cid is None or (base and attempted(base) > 0):
            continue
        out.append({"key": key, "base": base, "issue": record.get("issue"),
                    "thread": str(record.get("thread") or ""), "cid": cid,
                    "text": text,
                    "marker": str(record.get("marker") or ""),
                    "name": str(record.get("name") or "")})
    return out


def retry(ctx: AssistantContext, index: dict) -> int:
    """Re-send unresolved assistant frames and settle each result in its table."""
    sent = 0
    for plan in candidates(index, attempted=ctx.store.action_attempted):
        result = ctx.dispatch(action(
            plan["thread"], int(plan["issue"] or 0), plan["cid"], plan["key"],
            plan["text"], plan["marker"], plan["name"], ctx.now()))
        record = (index.get(TABLE) or {}).get(plan["key"])
        if isinstance(record, dict):
            settle(ctx, index, key=plan["key"], record=record, result=result,
                   thread=plan["thread"], cid=plan["cid"], issue=plan["issue"])
            if result.get("dispatched"):
                sent += 1
    return sent
