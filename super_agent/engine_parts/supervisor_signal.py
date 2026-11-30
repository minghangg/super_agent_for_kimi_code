"""A supervisor's own ``退回``/``收口`` must wake the PM (#165 §1 判据 5).

Before #165 the wake chain broke here: ``parse_review`` requires a QA session
key, which is correct (``完工`` is also every worker's "I finished"), but
``envelope.legacy_map`` reused that parser, so a supervisor's ``退回`` became
``envelope.unknown`` and no frame was built. The PM only found out by luck -
a receipt sentinel or its own polling - which is what the user saw as "你退回
#155，通知链就断了".

Two responsibilities, both triggered from the one place that already sees every
triaged comment (``triage_batch``) and both kept out of ``engine.py`` so the
wake rule is readable on its own:

* :func:`wake` - a ``supervisor_reject``/``supervisor_close`` envelope sends one
  PM frame. It reuses ``_route_pm_frame`` (same ``pm_frames`` ledger, same
  at-most-once attempt counter) rather than opening a second notification path:
  two paths for one wake is how the same PM gets rung twice, or neither.
* :func:`record_mismatch` - the envelope was not built although the table says
  it should have been. One line in ``envelope_unknown.log``, deduped by
  ``do + role``, and a counter the front page reads (#165 §3).

Nothing here imports the engine: the caller passes it in, which keeps the
module testable with a stand-in and keeps the dependency direction one way.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .. import envelope_actions as actions
from .. import envelope_unknown as unknown_log
from .. import issuekey


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def wake(engine, index: dict, thread: str, issue: int, comment: dict,
         env: dict) -> str:
    """Send the PM one frame for a supervisor signal. Returns the triage state.

    The frame is an **exception** frame: a supervisor's ``退回`` means the work
    came back, which is neither a release nor "nothing to see". The wording is
    built by ``frame_text.supervisor_signal_text`` so every frame's text stays
    in one file.

    A supervisor that is the only reader of its own message is a loop, and a
    frame addressed to a session that wrote it is one nobody can act on - the
    same rule ``_escalation_from_supervisor`` already applies to ``告警``.
    """
    kind = signal(env)
    if not kind:
        return ""
    cid = int(comment.get("id") or 0)
    from . import frame_text as frame_text_mod

    verdict = {"state": "blocked", "signal": kind, "delivery": None}
    text = frame_text_mod.supervisor_signal_text(issue, cid, kind)
    record = engine._route_pm_frame(
        index, thread, issue, comment, verdict, exception=True,
        reason=f"supervisor {kind}", action_key=f"sup_signal:{thread}:{cid}",
        body_text=text)
    engine.store.log_event({
        "type": "route.supervisor_signal", "at": _now(), "thread": thread,
        "comment_id": cid, "kind": kind,
        "dispatched": bool(record.get("dispatched")),
        "reason": str(record.get("reason") or ""),
    })
    return "tracked"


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
    from .. import markers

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


__all__ = ["log_path", "record_mismatch", "signal", "wake"]
