"""One issue's round: the flow gate, the read, the gates, and the consumption.

Why this module exists (P4-7 后续队列): ``Engine._round_issue`` was a 200-line
chain of decisions spread over four private methods, each one calling the next,
so the *order* - which is the whole rule - could only be read by jumping around
a 3.6k-line class. The chain is:

1. **flow gate** - a conflicting or switched ``flow:*`` stops this issue before a
   single comment is triaged, because the branch decides what the comments mean
   (``flow_gate``);
2. **read** - one walk, two answers: the rows this round may consume and the
   history the AT projection is rebuilt from (``collect.read_issue``);
3. **requirement gate** - the AT projection is rebuilt only from a *complete*
   history walk, otherwise the issue pauses (``requirement_gate.apply``);
4. **assignment sync** - create/refresh the rows the session stream says exist
   (``sync_assignments``), after the projection because a live binding is not
   permission to work before the exact revision was approved;
5. **triage** - one comment at a time, in id order (``triage_batch``);
6. **cursor** - advanced only over the rows actually consumed, never over the
   highest row read (``consume.advance_cursor``).

The invariants that must not move with the code:

* **the cursor moves only on consumed comments** - a paused read, a refused
  batch and a rebuild that could not prove its rows all leave the position byte
  for byte;
* **event names and ledger keys are the caller's** - every ``log`` row is built
  here exactly as it was inline, so the audit trail is unchanged;
* **one action per round is a property of dispatch, not of this chain** - this
  module routes comments to the existing routers and never dispatches;
* **``needs_person`` and the source-fatal flag keep their meaning** - a fault is
  reported once, with the same reason strings, and ``source_fatal`` stops the
  round exactly as before.

Plain functions over explicit contexts, the same shape ``close_reconcile``,
``review_routes`` and ``replay`` took. Nothing here reads an attribute of the
engine object; a fake context drives every branch.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from .. import flow as flow_mod
from .. import issuekey, session_events
from . import collect as collect_mod
from . import fault_report as fault_report_mod
from . import pause as read_pause_mod
from . import requirement_gate as requirement_gate_mod


@dataclass
class IssueContext:
    """One issue's round state plus the engine seams it needs, passed in.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._round_issue`` or ``engine._flow_gate``)
    is still what runs.
    """

    store: object
    cfg: dict
    source: object
    now: Callable[[], str]
    thread_key: Callable[[int], str]
    flow_selection: Callable[[int], tuple[str, str]]
    at_mode: Callable[[int], bool]
    pause_read: Callable[..., None]
    note_collected: Callable[..., bool]
    advance_cursor: Callable[..., None]
    drain_queue: Callable[[str, dict], None]
    append_needs_person: Callable[[dict, str, dict], bool]
    apply_requirement_comments: Callable[..., object]
    save_requirement_projection: Callable[[dict, str], None]
    sync_assignments: Callable[[dict, str, int], dict]
    triage_batch: Callable[..., int]
    probe_fault: Callable[[], str]
    probe_fatal: Callable[[], bool]
    clear_probe_fault: Callable[[], None]


@dataclass
class AssignmentContext:
    """The seams ``sync_assignments`` needs: the stream, the map, the bindings.

    Split from :class:`IssueContext` because assignment sync answers a different
    question (which sessions are bound) from the read chain (which comments are
    new), and a caller that only reads should not have to supply both.
    """

    store: object
    now: Callable[[], str]
    session_stream: Callable[[], tuple]
    sid_archived: Callable[[str], bool]
    load_issue_sessions: Callable[[], dict]
    at_mode: Callable[[int], bool]
    requirement_current: Callable[[dict, str], object]
    at_sid: Callable[[str], str]
    append_needs_person: Callable[[dict, str, dict], bool]
    mark_assignments_unreadable: Callable[[str], None]


def run_issue(ctx: IssueContext, issue: int, index: dict, cursor: dict,
              max_comments: int, summary: dict, max_pages: int = 10) -> None:
    """One issue: flow gate, read, requirement gate, consumption.

    The flow gate comes first because a conflicting or switched flow must stop
    this issue before a single comment is triaged: the branch decides what the
    comments mean, so reading them under the wrong one would attach them to the
    wrong state machine.
    """
    issue = int(issue)
    key = ctx.thread_key(issue)
    legacy = str(issue)
    summary["issues"] += 1
    issues = index.setdefault("issues", {})
    rec = issues.setdefault(key, {"state": "idle", "comments_seen": 0,
                                  "needs_person": []})
    try:
        read_and_consume(ctx, issue, index, cursor, max_comments, summary,
                         max_pages, key, legacy, rec)
    finally:
        # The queue is drained per issue, always - including on the path where
        # this issue produced nothing. The first delivery only ever ``put``, so
        # the bound filled with the first ``max_batches`` issues and every later
        # one was refused for ever; that is starvation, not backpressure
        # (#130 QA P0-4).
        ctx.drain_queue(key, summary)


def flow_gate(ctx: IssueContext, issue: int, index: dict, key: str, rec: dict,
              summary: dict) -> bool:
    """Does this issue pass the flow gate? ``False`` means "stop this issue".

    A conflicting tag pair stops it (nobody may guess which branch applies), and
    a **changed** flow pauses the unfinished assignments from the old branch: an
    Assignment bound to one branch is not carried into the other. The switch is
    reported once, with the paused ids, so a person can see what stopped.
    """
    selected_flow, flow_error = ctx.flow_selection(issue)
    previous_flow = str(rec.get("flow") or "")
    rec["flow"] = selected_flow
    if flow_error:
        paused = asg_mod.pause_for_flow(index, key, "flow.conflict[user]")
        rec["state"] = "needs_person"
        ctx.append_needs_person(index, key, {
            "comment_id": 0, "reason": "flow.conflict[user]", "at": ctx.now()})
        summary["needs_person"] += 1
        ctx.store.log_event({"type": "flow.rejected", "at": ctx.now(),
                             "issue": issue, "reason": flow_error,
                             "assignments_paused": paused})
        return False
    if previous_flow in (flow_mod.AT, flow_mod.STANDARD) \
            and previous_flow != selected_flow:
        reason = f"flow.changed:{previous_flow}->{selected_flow}"
        paused = asg_mod.pause_for_flow(index, key, reason)
        ctx.store.log_event({"type": "flow.changed", "at": ctx.now(),
                             "issue": issue, "previous": previous_flow,
                             "current": selected_flow,
                             "assignments_paused": paused})
        ctx.append_needs_person(index, key, {
            "comment_id": 0, "reason": "flow.switch_pause[user]",
            "at": ctx.now()})
    return True


def mark_assignments_unreadable(host, detail: str) -> None:
    """Fail closed: one degraded flag, one reason kept for the next reader.

    Called when the session stream cannot be read: no assignment is created
    from an empty answer, and health carries the reason (an empty loop that
    looks healthy is the one outcome this must never produce).
    """
    host.degraded = True
    host._assignments_error = str(detail)


def read_and_consume(ctx: IssueContext, issue: int, index: dict, cursor: dict,
                     max_comments: int, summary: dict, max_pages: int,
                     key: str, legacy: str, rec: dict) -> None:
    """The read -> gate -> triage -> cursor chain for one issue."""
    if not flow_gate(ctx, issue, index, key, rec, summary):
        return
    rec["title"] = rec.get("title") or ctx.source.title(issue)
    # Qualified key first, legacy second: a mixed file converges instead of
    # re-reading comments already consumed under the old form.
    cur = int(issuekey.read_both(cursor.get("issues") or {}, key, legacy) or 0)
    every = int((ctx.cfg.get("github") or {}).get("delivery_recovery_every") or 3)
    seq = int((index.get("meta") or {}).get("round_seq") or 0)
    qa_recovery, delivery_recovery = collect_mod.recovery_flags(
        index.get("assignments") or {}, key,
        terminal=asg_mod.TERMINAL_STATES,
        output_cids=asg_mod.assignment_cids,
        due=every <= 1 or seq % every == 0)
    if delivery_recovery:
        ctx.store.log_event({"type": "delivery.recovery_read", "at": ctx.now(),
                             "thread": key, "issue": int(issue),
                             "reason": "worker live, no delivery recorded"})
    at_mode = ctx.at_mode(issue)
    read = collect_mod.read_issue(
        ctx.source, issue, key, rec, cur, at_mode=at_mode,
        qa_recovery=qa_recovery, delivery_recovery=delivery_recovery,
        max_comments=max_comments,
        max_pages=max_pages, summary=summary,
        pause_read=lambda rows, budget: ctx.pause_read(
            index, key, issue, cur, rows, budget, summary),
        log=ctx.store.log_event)
    fresh = read.fresh
    history_rows = read.history_rows
    history_done = read.history_done
    rows_read = read.rows_read
    paused_now = read.paused_now
    read_paused = read.skipped
    accepted = True
    if not read.skipped:
        if not paused_now and read.batch is not None:
            accepted = ctx.note_collected(key, read.batch, cur, fresh,
                                          summary, index=index, cursor=cursor)
        # A refused batch was not collected, so it may not be consumed: the
        # rows stay above the cursor and the next round reads them again.
        # Consuming here and advancing the cursor is exactly the loss the
        # bound exists to prevent.
        if accepted:
            summary["comments_new"] += len(fresh)
    if at_mode and not read_paused:
        # Rebuild from the Issue, not from the cursor: approval may predate
        # at_mode being enabled. The projection is only a disposable cache.
        # The gate (and why a prefix must never be written as if it were the
        # listing) lives in ``engine_parts.requirement_gate``.
        requirement_gate_mod.apply(
            index, key, issue, history_done=history_done,
            history_rows=history_rows, fresh=fresh, rows_read=rows_read,
            paused_now=paused_now,
            pause_history=lambda rows: read_pause_mod.pause_history(
                index, key, issue, rows, summary,
                reason="the requirement history walk did not reach the "
                       "last page",
                append=ctx.append_needs_person, log=ctx.store.log_event),
            apply_rows=lambda rows: ctx.apply_requirement_comments(
                index, key, rows),
            save_projection=lambda: ctx.save_requirement_projection(
                index, key),
            log=ctx.store.log_event)
    # Requirement projection precedes session discovery: a live binding is
    # not permission to work before the exact revision has been approved.
    synced = ctx.sync_assignments(index, key, issue)
    summary["assignments"] += len(synced.get("created") or [])
    fault = ctx.probe_fault()
    if fault:
        summary["errors"].append(f"session probe: {fault}")
        if ctx.probe_fatal():
            summary["source_fatal"] = True  # same rule as the source: stop now
        ctx.clear_probe_fault()

    ctx.triage_batch(index, issue, key, rec, fresh, accepted=accepted,
                     summary=summary)

    if fresh and accepted:
        ctx.advance_cursor(key, cursor, cur, fresh)
    else:
        # Never move the cursor on a round that consumed nothing: a paused
        # issue (no read at all) must keep its position byte for byte, and a
        # batch the queue **refused** was not consumed either - advancing
        # here would put the refused rows below the cursor, and no later
        # round would ever read them again.
        cursor.setdefault("issues", {}).setdefault(key, cur)


def sync_assignments(ctx: AssignmentContext, index: dict, thread: str,
                     issue: int) -> dict:
    """Create/refresh assignments for ``thread`` from the session stream.

    The stream is the source of truth; ``issue_sessions.json`` only
    cross-checks it. When the stream cannot be read this refuses to create
    anything and marks the engine degraded - an empty loop that looks
    healthy is the one outcome this must never produce.
    """
    try:
        events_path, _sessions = ctx.session_stream()
        events = session_events.load_events(events_path)
        state = session_events.replay(events)
    except Exception as exc:  # noqa: BLE001  fail closed, report why
        text = fault_report_mod.describe(exc)
        ctx.mark_assignments_unreadable(text)
        ctx.store.log_event({"type": "assignment.stream_unreadable",
                             "at": ctx.now(), "thread": thread, "error": text})
        return {"created": [], "updated": [], "conflict": [],
                "unreadable": text}
    live = asg_mod.live_bindings(state, thread, issue)
    # The lifecycle stream is the source of truth *except* for archiving: an
    # archive done through the session API writes no ``session.archived`` row,
    # so a stream-only view keeps treating a closed session as a live binding
    # and the next round forks ``asg_<issue>_<role>_2`` on the same sid. Ask
    # the server about the *candidates only* (one cached answer per sid per
    # round) and drop the confirmed-archived ones.
    offstream = sorted({b["sid"] for b in live if ctx.sid_archived(b["sid"])})
    if offstream:
        ctx.store.log_event({"type": "assignment.archived_offstream",
                             "at": ctx.now(), "thread": thread,
                             "issue": int(issue), "sids": offstream,
                             "source": "session_info"})
        live = asg_mod.live_bindings(state, thread, issue,
                                     archived=set(offstream))
    crosscheck = set()
    ledger = ctx.load_issue_sessions().get(thread) or {}
    if isinstance(ledger, dict):
        for entry in ledger.values():
            sid = str((entry or {}).get("session") or "")
            if sid:
                crosscheck.add(sid)
    requirement = None
    if ctx.at_mode(issue):
        requirement = ctx.requirement_current(index, thread)
        held = asg_mod.supersede(index, thread, requirement)
        if held:
            ctx.store.log_event({"type": "assignment.waiting_requirement",
                                 "at": ctx.now(), "thread": thread,
                                 "assignments": held,
                                 "revision": (requirement or {}).get(
                                     "revision")})
        if not ctx.at_sid(thread):
            ctx.append_needs_person(index, thread, {
                "comment_id": 0, "reason": "at.session_missing[user]",
                "at": ctx.now()})
        if not requirement or str(requirement.get("status")) not in (
                "approved", "dispatched"):
            if live:
                ctx.store.log_event({
                    "type": "assignment.requirement_refused",
                    "at": ctx.now(), "thread": thread,
                    "status": (requirement or {}).get("status"),
                    "bindings": len(live)})
                ctx.append_needs_person(index, thread, {
                    "comment_id": 0,
                    "reason": "requirement.not_approved[user]",
                    "at": ctx.now()})
            return {"created": [], "updated": [], "conflict": [],
                    "crosscheck": [], "resumed": [],
                    "requirement_refused": True}
    out = asg_mod.sync(index, thread, issue, live, crosscheck=crosscheck,
                       requirement=requirement)
    if out["conflict"]:
        ctx.store.log_event({"type": "assignment.source_conflict",
                             "at": ctx.now(), "thread": thread,
                             "conflict": out["conflict"]})
    return out
