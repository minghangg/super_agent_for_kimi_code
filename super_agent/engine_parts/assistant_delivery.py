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

The dispatch itself lives here rather than on ``Engine`` because it is one frame
with one rule: #169 may add it, and a change that makes ``engine.py`` longer is a
change this repository refuses (``worker.md`` §3.1.1). Everything it needs is a
host that can ``_dispatch`` - no host state is read.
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


def is_long_lived(marker: str) -> bool:
    """Does this delivery marker name a role whose report only the SR can act on?"""
    return str(marker or "").upper() in LONG_LIVED_MARKERS


def delivery_text(issue, marker: str, name: str, cid) -> str:
    """The one line the supervisor reads for such a report."""
    marker = str(marker or "?")
    name = str(name or "?")
    return f"【交付】#{int(issue)} {marker} 完工（{name}，cid {cid!r}）"


def frame_key(thread: str, cid) -> str:
    """``assistant_delivery:<thread>:<cid>`` - its own namespace in ``pm_frames``.

    One table (the frame ledger the retry pass reads) and its own prefix, the
    same split ``at:<thread>:<cid>`` uses inside ``release_frames``: a delivery
    frame must never be read as "this release rang".
    """
    return f"assistant_delivery:{thread}:{cid}"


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
    frames = index.setdefault("pm_frames", {})
    if not isinstance(frames, dict):
        frames = index["pm_frames"] = {}
    record = frames.get(key)
    record = dict(record) if isinstance(record, dict) else {
        "thread": thread, "comment_id": cid, "at": now}
    record.update({"issue": int(issue), "kind": "assistant_delivery",
                   "exception": False, "text": text, "marker": marker,
                   "name": name, "action_id": base})
    frames[key] = record
    if host.store.action_attempted(base) > 0:
        return {"dispatched": False, "reason": "already attempted",
                "action_id": base}
    result = host._dispatch({
        "kind": "bus_inject", "event": "event.agent.supervisor",
        "issue": int(issue), "thread": thread, "input_ref": cid,
        "assignment_id": key, "origin_role": "engine",
        "target_role": "supervisor",
        "payload": {"thread": thread, "issue": int(issue),
                    "review_comment_id": cid, "kind": "assistant_delivery",
                    "marker": marker, "name": name, "at": now,
                    "text": text}})
    record["ok"] = bool(result.get("ok")) if result.get("dispatched") else False
    record["refused"] = bool(result.get("refused"))
    host.store.log_event({
        "type": "route.decided", "at": now, "thread": thread,
        "comment_id": cid, "to": "supervisor", "origin": "assistant",
        "marker": marker,
        "dispatched": bool(result.get("dispatched")),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason") or "",
    })
    if not result.get("dispatched"):
        host._note_undeliverable(
            index, thread, cid,
            f"{marker} 完工评论无法通知 supervisor："
            f"{result.get('reason') or 'unknown'}",
            issue=issue, to="supervisor", once_key=f"asst:{key}")
    return result
