"""The two verdict ledgers: one shape, two books, never one.

Why this module exists (ISS-130 §3.1.1 cleanup): the PM and AT verdict ledgers
are written the same way - newest comment wins, one record per thread, and the
role's own stall counter is cleared - while staying **separate** tables. That
separateness is the whole point: an AT answer that reset the PM watchdog would
hide a PM that never spoke, and the two silences are different facts. Sharing one
writer is what makes "separate tables, same shape" visible in one place instead
of two copies drifting apart.

:func:`frame_key`, :func:`announced` and :func:`mark_frame` are the same book
from the other side: the AT frame's one-shot record in ``release_frames``, which
is what makes a re-read comment silent. They live here because
:func:`frame_record` already writes that record, and a key namespace without its
reader and writer is a rule with no home.

The **release** namespace of the same table is here for the same reason
(``release:<thread>:<delivery>``): :func:`release_key`,
:func:`release_announced` and :func:`mark_release`. Both namespaces answer "has
this already rung?"; they differ in identity - a release is the *delivery* a
frame judges, an AT frame is the *comment* that produced it. ``release_frames``
therefore has one owner, and a reader can see both keys without leaving this
module.
"""
from __future__ import annotations


def record(index: dict, thread: str, verdict: dict, cid, *, now: str,
           table: str = "at_verdicts", stall: str = "at_stall") -> dict:
    """Commit one verdict; returns the record written.

    ``stall`` may be empty for a role with no watchdog of its own. The counter is
    popped rather than reset, because a verdict ends the hold the counter was
    about - the next hold starts from zero.
    """
    ledger = index.setdefault(table, {})
    if not isinstance(ledger, dict):
        ledger = index[table] = {}
    record_ = {"thread": thread, "comment_id": int(cid),
               "state": str(verdict.get("state") or ""),
               "matched": str(verdict.get("matched") or ""),
               "issue": verdict.get("issue"), "at": now}
    for extra in ("requirement_id", "revision", "requirement_hash"):
        if extra in verdict:
            record_[extra] = verdict.get(extra)
    ledger[thread] = record_
    if stall and isinstance(index.get(stall), dict):
        index[stall].pop(thread, None)
    return record_


def frame_key(thread: str, cid) -> str:
    """``at:<thread>:<cid>`` - one namespace inside ``release_frames``.

    The table is reused, the key is not shared: a release key is derived from
    the *delivery* a frame judges, an AT frame is keyed by the comment that
    produced it (a question is about the comment, not a delivery, and two
    questions on one reworked thread are two questions). The prefix is what
    keeps an AT comment from ever being read as "this release rang".
    """
    return f"at:{thread}:{cid}"


def announced(index: dict, thread: str, cid) -> dict | None:
    """The AT frame already sent for this comment, or ``None``."""
    rows = index.get("release_frames")
    if not isinstance(rows, dict):
        return None
    row = rows.get(frame_key(thread, cid))
    return row if isinstance(row, dict) else None


def verdict(index: dict, thread: str) -> dict | None:
    """The AT verdict recorded for ``thread``, or ``None``.

    Only a mapping counts: a stored scalar is a damaged record, and answering
    it would make every reader downstream re-check the shape.
    """
    record = (index.get("at_verdicts") or {}).get(thread)
    return record if isinstance(record, dict) else None


def mark_frame(index: dict, thread: str, cid, *, kind: str, now: str) -> dict:
    """Record that this AT comment's frame landed - after it landed."""
    rows = index.setdefault("release_frames", {})
    if not isinstance(rows, dict):
        rows = index["release_frames"] = {}
    key = frame_key(thread, cid)
    row = rows.get(key)
    row = dict(row) if isinstance(row, dict) else {"key": key, "at": now}
    row.update({"thread": thread, "source": "at",
                "comment_id": int(cid), "kind": kind})
    rows[key] = row
    return row


def release_key(index: dict, thread: str, cid, declared=None, *,
                delivery_for) -> str:
    """Identity of the **release** a frame is about: the delivery it judges.

    A release is "this delivery got a clean verdict", so the delivery comment is
    its identity - not the round, not the newest delivery on the thread, and not
    whichever comment happened to arrive first.

    ``cid`` is **the comment being judged** (the QA pass or the PM verdict), and
    it is used only to find the assignment that comment belongs to. It is not a
    fallback number: a key derived from it is a different key from the one the
    other comment about the same release computes.

    A thread with two worker assignments (the rework case) has two deliveries.
    Picking the newest would give the reworked delivery's key to a comment that
    judged the first one - the same release would then be counted twice. The
    assignment that **this** comment belongs to is the only thing that answers
    "which delivery is this about".
    """
    delivery = delivery_for(index, thread, cid, declared)
    return f"release:{thread}:{delivery}"


def release_announced(index: dict, thread: str, cid, declared=None, *,
                      delivery_for) -> dict | None:
    """The frame already sent for this release, or ``None``.

    This is an **event** ledger, not a state question: it answers "has this
    release already rung?" rather than "is there a PM verdict right now". The
    difference is the whole point - a verdict arrives in a later round than the
    QA pass, so a state question asked at gate time answers "no" in both rounds
    and rings twice.
    """
    rows = index.get("release_frames")
    if not isinstance(rows, dict):
        return None
    key = release_key(index, thread, cid, declared, delivery_for=delivery_for)
    row = rows.get(key)
    return row if isinstance(row, dict) else None


def mark_release(index: dict, thread: str, cid, *, source: str, comment_id,
                 declared=None, delivery_for, now: str) -> dict:
    """Record that this release has rung - **after** the frame landed.

    The ledger means "this has happened", so it is written only when the
    dispatch says it happened. Writing it before the dispatch turns a crash in
    between into a release that is permanently lost with nothing for a person to
    read: the next round sees "already announced" and the frame was never sent.
    Left unwritten, the next round simply retries.
    """
    rows = index.setdefault("release_frames", {})
    if not isinstance(rows, dict):
        rows = index["release_frames"] = {}
    key = release_key(index, thread, cid, declared, delivery_for=delivery_for)
    row = rows.get(key)
    row = dict(row) if isinstance(row, dict) else {"key": key, "at": now}
    row.update({"thread": thread, "source": source,
                "comment_id": int(comment_id)})
    rows[key] = row
    return row


def frame_record(existing, *, thread: str, cid, issue, kind: str,
                 exception: bool, question_url: str, text: str,
                 action_id: str, now: str, delivery=None) -> dict:
    """The AT frame record, written **before** the dispatch.

    Snapshot first, dispatch second: a crash between them loses one send and
    never the decision. The record is what a retry reads, so it must carry
    everything the frame needs (text included) without re-deriving it.
    """
    record = dict(existing) if isinstance(existing, dict) else {
        "thread": thread, "comment_id": cid, "at": now}
    record.update({"exception": bool(exception), "issue": int(issue),
                   "kind": kind, "question_url": question_url,
                   "text": text, "action_id": action_id})
    if delivery is not None or "delivery" in record:
        record["delivery"] = delivery
    return record


def supervisor_record(existing, *, thread: str, cid, review: dict,
                      action_id: str, now: str) -> dict:
    """The supervisor notice record, written **before** the dispatch.

    A crash between the write and the send loses one send, never the decision,
    and the retry pass reads ``sup_eligible`` back from this record. ``fix_needed``
    is stored beside the verdict because the retry sees a stub review and must not
    re-derive the decision from it.
    """
    record = dict(existing) if isinstance(existing, dict) else {
        "thread": thread, "comment_id": cid, "at": now,
        "verdict": str(review.get("verdict") or ""),
        "fix_needed": review.get("fix_needed")}
    record["sup_eligible"] = True
    record["action_id"] = action_id
    return record


def route_action(thread: str, issue: int, cid, payload: dict, event: str, *,
                 target_role: str, origin_role: str,
                 assignment_id: str) -> dict:
    """A dispatch record whose id is the route key, not a hash.

    ``_dispatch`` derives the action id from ``assignment + verb + input_ref``;
    naming the route as the "assignment" keeps the route's attempt counter
    findable from ``index["routes"]``.
    """
    return {"kind": "bus_inject", "event": event, "issue": issue,
            "thread": thread, "input_ref": str(cid),
            "assignment_id": assignment_id,
            "origin_role": origin_role, "target_role": target_role,
            "payload": payload}
