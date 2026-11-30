"""Long-lived roles whose 完工 comment has no Assignment - and must still be heard.

Why this module exists (#169, user ruling 2026-11-30, point 5): a scout, steward
or auditor delivers findings on an issue without holding an Assignment. The
engine triages that comment as a delivery, cannot match an Assignment, files
``assignment.unmatched`` and moves on - so the **supervisor**, the one reader
whose next move depends on that report, was never told. The report says exactly
what the user observed ("scout 的完工评论后，引擎自动通知 SR": in code it never
existed).

What this is not: a second delivery path. Worker and QA deliveries already reach
their readers through the Assignment they belong to (and through the PM, which is
where a QA verdict belongs). Adding a frame for them is the noise #143 removed.

Why a **list of markers** and not the five-part ``notify`` field: measured on
#148, worker and QA deliveries also write ``notify=supervisor``, so routing by
that field would wake the supervisor for every worker delivery - the exact
regression this guard exists to avoid (scout report §10.5).

Why ``origin_role="engine"`` and not the role that spoke: the comment is the
trigger, the engine is the sender. The payload names the marker and the key, so a
reader can tell who wrote what without the routing pretending to be that role.

**Its own ledger, and that is the point (#169 QA P0-1).** The first version wrote
this frame into ``index["pm_frames"]`` - the table the PM verdict retry reads.
Its shape was indistinguishable from a PM verdict: ``ok=False`` with an
``exception`` key made ``_retry_pm_frames`` re-send it as a ``pm_verdict`` frame,
and ``_settle_frame`` then wrote ``release_frames`` from ``exception=False``,
under the *same* key a real verdict uses. Measured: the retry emitted
``kind=pm_verdict`` carrying 交付 text, wrote ``release:thread:9001`` with
``source="pm"``, and the real PM ``ready`` was swallowed as "this release already
rang" - the exact loss this issue exists to remove.

So the ledger is ``index["assistant_frames"]`` and the retry pass is its own
(:func:`candidates`). A shared table plus a discriminator would put two meanings
behind one field, which is the class of bug above.
"""
from __future__ import annotations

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


def route(host, index: dict, thread: str, issue: int, comment: dict,
          delivery: dict, *, now: str, action_id) -> dict:
    """Tell the supervisor a long-lived role delivered; at most once.

    ``host`` supplies ``_dispatch``, ``store`` and ``_note_undeliverable``. The
    decision is recorded **before** the dispatch and whether or not it lands: a
    record that only existed after a successful send would be re-created by the
    retry pass as a new decision, and "did this report ring" would depend on the
    network.

    At-most-once is the **attempt counter**, not the record's presence: the
    recovery read re-reads the window on purpose, so a comment this engine
    already answered arrives again with the same id. Measured (#169): without
    this gate the frame was sent twice on the third round.
    """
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
    if host.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    result = host._dispatch(action(thread, issue, cid, key, text, marker,
                                   name, now))
    host.store.log_event({
        "type": "route.decided", "at": now, "thread": thread,
        "comment_id": cid, "to": "supervisor", "origin": "assistant",
        "kind": "assistant_delivery", "marker": marker,
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or "",
    })
    return settle(host, index, key=key, record=record, result=result,
                  thread=thread, cid=cid, issue=issue)


def settle(host, index: dict, *, key: str, record: dict, result: dict,
           thread: str, cid, issue) -> dict:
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
    host._note_undeliverable(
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
