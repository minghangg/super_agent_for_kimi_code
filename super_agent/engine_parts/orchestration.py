"""Round orchestration: begin, read issues, and close the round out.

Why this module exists (P4-7-A): ``engine.py`` held the three phases as
methods, so each of them could only be read next to the other 3.9k lines of
the class. They are moved here as plain functions over an explicit
:class:`RoundContext`. The context carries **values** (store, config, source,
the round's own :class:`RoundState`) and the **seams** the engine supplies;
this module never reads an attribute of the engine object, and the engine
keeps one thin forwarder per phase.

The three phases answer different questions and fail differently: the first
decides whether the round may start at all, the second can lose one issue
without losing the round, and only the third decides whether the round counts.

Ordering rules that must not move with the code:

* ``round_seq`` advances in ``begin_round``, before anything is read, so a
  round that later fails still has a number (see :mod:`engine_parts.round`).
* A cursor that cannot be trusted is refused in ``begin_round``: the refusal
  is not a per-issue fault that the issue loop could swallow.
* The archive pass skips a thread whose read failed this round, and the index
  is written before close reconciliation reads it.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .. import issuekey, needs
from . import close_loop as close_loop_mod
from . import fault_report as fault_report_mod
from . import project_runtime as project_runtime_mod
from . import round as round_mod
from . import source_faults as source_faults_mod
from .round import RoundState


@dataclass
class RoundContext:
    """One round's state plus the engine seams it needs, passed explicitly.

    The seams are callables, not the engine: a function here can be driven by
    a fake context in a test, and no member of the host object is reachable
    from this module. Every seam is resolved by the engine at call time, so an
    instance-level override (a test patching ``engine._round_issue``) is still
    what runs.
    """

    store: object
    cfg: dict
    source: object
    mode: str
    role: str
    dispatch_enabled: bool
    now: Callable[[], str]
    projects: object | None
    # -- round-scoped host state, reached only through these --------------
    reset_round_flags: Callable[[], None]
    reset_round_caches: Callable[[], None]
    note_index_state: Callable[[], str]
    note_stream_state: Callable[[], str]
    stream_error: Callable[[], str]
    supervisor_sid: Callable[[dict], str]
    set_round_state: Callable[[RoundState], None]
    set_live_issues: Callable[[set], None]
    mark_degraded: Callable[[], None]
    publish_health: Callable[..., dict]
    skip_write_back: Callable[[], None]
    # -- per-issue and per-thread work ------------------------------------
    sync_allowlist_issues: Callable[[list, dict], dict]
    thread_key: Callable[[int], str]
    run_issue: Callable[..., None]
    # -- retries, archive and close passes --------------------------------
    retry_routes: Callable[[dict], int]
    retry_supervisor_routes: Callable[[dict], int]
    retry_pm_frames: Callable[[dict], int]
    retry_assistant_frames: Callable[[dict], int]
    archive_thread: Callable[..., dict]
    prepare_archive_pass: Callable[[], None]
    resolve_closed_needs: Callable[[dict], int]
    round_issue_closeouts: Callable[[dict], list]
    round_closed_threads: Callable[[dict], list]
    remind_release_timeouts: Callable[[dict], int]
    check_pm_stall: Callable[[dict], int]
    check_at_stall: Callable[[dict], int]
    # -- values that move between the phases ------------------------------
    index: dict = field(default_factory=dict)
    cursor: dict = field(default_factory=dict)
    state: RoundState | None = None
    prep: dict = field(default_factory=dict)


def _open_round(ctx: RoundContext) -> None:
    """Load the index and cursor, and reset everything that is round-scoped."""
    store = ctx.store
    ctx.index = store.load_index()
    # Checked before anything else so the health snapshot and the
    # ``index.unreadable`` event exist even when the write-back is refused at
    # the end of the round (see the two save sites in ``run_global_phase``).
    ctx.reset_round_flags()
    ctx.note_index_state()
    # ISS-79 F: a declared-but-absent session stream must not turn into a
    # quiet round. Checked here, before any issue is read, so the fault is in
    # health and in the event log even when the round finds no comments.
    ctx.note_stream_state()
    # ISS-74 C(a): resolve the supervisor sid once per round even when no
    # frame needs it. A malformed id otherwise stayed invisible until it was
    # used - and then the symptom was a refused *frame*, not the id.
    ctx.supervisor_sid(ctx.index)
    # A cursor that cannot be trusted is refused **before** anything is read:
    # with a verdict requiring a session key (issue #87), re-reading an issue's
    # whole history turns every older verdict into an ``unverified`` row.
    # ``engine.allow_empty_cursor`` is the explicit "re-scan everything
    # deliberately" answer, never a default.
    allow_empty = bool((ctx.cfg.get("engine") or {}).get("allow_empty_cursor"))
    ctx.cursor = store.load_cursor(strict=not allow_empty)
    # Both caches are round-scoped: the stream snapshot is re-read lazily and
    # each candidate sid is asked of the server at most once per round.
    ctx.reset_round_caches()
    # Legacy numeric keys are copied forward once, before anything reads them:
    # from here on every write uses the qualified form.
    repo = str((ctx.cfg.get("github") or {}).get("repo") or "")
    if issuekey.is_repo(repo):
        issuekey.migrate(ctx.index, ctx.cursor, repo, log_event=store.log_event)


def _poll_allowlist(ctx: RoundContext) -> str:
    """Hot reload before reading anything; a broken file keeps the old copy."""
    if ctx.projects is None:
        return ""
    try:
        polled = ctx.projects.poll()
        return str(polled.get("error") or "")
    except Exception as exc:  # noqa: BLE001  never abort a round
        return f"{type(exc).__name__}: {exc}"


def begin_round(ctx: RoundContext) -> RoundContext:
    """Everything that must succeed before a single comment is read.

    A refused cursor raises here, and that is the point: the refusal is not a
    per-issue fault that the issue loop could swallow.
    """
    _open_round(ctx)
    allowlist_reload = _poll_allowlist(ctx)
    gh_cfg = ctx.cfg.get("github") or {}
    max_issues = int(gh_cfg.get("max_issues") or 20)
    max_comments = int(gh_cfg.get("max_comments_per_issue") or 50)
    max_pages = int(gh_cfg.get("max_comment_pages") or 10)

    summary = {"mode": ctx.mode, "dispatch_enabled": ctx.dispatch_enabled,
               "issues": 0, "comments_new": 0, "processed": 0,
               "needs_person": 0, "deliveries": 0, "assignments": 0,
               "read_paused": 0, "errors": []}
    if allowlist_reload:
        summary["allowlist_reload"] = allowlist_reload
    # ``round_seq`` moves here, unconditionally, before anything is read: a
    # round that later fails still has a number, so a stall can be dated and
    # ``round.start``/``round.end`` stay countable. ``run_count`` is the other
    # counter and only advances for a complete round (``engine_parts.round``).
    policy = round_mod.round_policy(gh_cfg)
    state = round_mod.RoundState.begin(ctx.index, ctx.cursor, policy)
    state.summary = summary
    ctx.state = state
    ctx.set_round_state(state)
    ctx.store.log_event({"type": "run.started", "at": ctx.now(),
                         "mode": ctx.mode, "round_seq": state.seq})
    ctx.prep = {"max_issues": max_issues, "max_comments": max_comments,
                "max_pages": max_pages, "allowlist_reload": allowlist_reload}
    return ctx


def _read_listing(ctx: RoundContext) -> list:
    """The live issue numbers; a dead source is a reportable state, not a raise.

    No fallback page (2026-11-28): a failed round reads nothing, so nothing is
    consumed and nothing is lost; the next good round reads it after creating
    the assignment it needs (sync precedes triage).
    """
    state = ctx.state
    summary = state.summary
    try:
        return ctx.source.issues(limit=int(ctx.prep["max_issues"]))
    except Exception as exc:  # noqa: BLE001  a dead source is a reportable state
        summary["errors"].append(f"issues: {type(exc).__name__}: {exc}")
        kind = source_faults_mod.classify(f"{type(exc).__name__}: {exc}")
        summary["source_fatal"] = summary.get("source_fatal") or kind == "fatal"
        state.source_ok = False
        ctx.store.log_event({"type": "source.failed", "at": ctx.now(),
                             "round_seq": state.seq, "kind": kind,
                             "error": f"{type(exc).__name__}: {exc}",
                             "trace": fault_report_mod.describe(exc)})
        return []


def _sync_live_set(ctx: RoundContext, issue_numbers: list) -> None:
    """Record the live set and keep the allowlist in step with it.

    The issue itself now says whether it is live (open, not on hold), so the
    allowlist is kept in step with that instead of being a hand-kept list. A
    failed sync is a warning: a read-only checkout must still run. A failed
    **source** is not a sync: leaving the overlay alone is what keeps the
    in-flight set from being emptied by a network blip.
    """
    state = ctx.state
    summary = state.summary
    ctx.set_live_issues({int(issue) for issue in issue_numbers})
    state.issues = [int(issue) for issue in issue_numbers]
    if issue_numbers and len(issue_numbers) >= int(ctx.prep["max_issues"]):
        summary["issues_truncated"] = int(ctx.prep["max_issues"])  # newest-first
    if state.source_ok:
        ctx.sync_allowlist_issues(issue_numbers, summary)
    else:
        summary["allowlist_kept"] = "source failed this round"


def run_issue_phase(ctx: RoundContext) -> None:
    """Read every live issue; one bad issue never ends the round.

    ``source_ok`` is recorded here because the allowlist sync below is gated on
    it: an issue list that came from a failed request is not "the live set",
    and syncing it would empty the overlay - after which every frame for every
    issue is refused until the source comes back.
    """
    state = ctx.state
    summary = state.summary
    issue_numbers = _read_listing(ctx)
    _sync_live_set(ctx, issue_numbers)

    # Whoever the bound refused last round is served first this round. A fixed
    # order plus a fixed cap is not backpressure, it is starvation: the same
    # first ``max_batches`` issues take the slots every round and the tail's
    # cursor never moves (#130 QA P0-4).
    for issue in issue_numbers:
        thread = ctx.thread_key(issue)
        try:
            ctx.run_issue(issue, ctx.index, ctx.cursor, ctx.prep["max_comments"],
                          summary, ctx.prep["max_pages"])
        except Exception as exc:  # noqa: BLE001  isolate one bad issue
            summary["errors"].append(f"issue {issue}: {type(exc).__name__}: {exc}")
            state.fail(thread)
            ctx.store.log_event({"type": "issue.error", "at": ctx.now(),
                                 "issue": int(issue),
                                 "error": f"{type(exc).__name__}: {exc}",
                                 "trace": fault_report_mod.describe(exc)})
    state.round_result.carry = round_mod.carry_remaining(state.round_result)


def _run_passes(ctx: RoundContext) -> None:
    """Retries, then the archive pass, then the closed-needs resolution."""
    summary = ctx.state.summary
    ctx.retry_routes(ctx.index)
    ctx.retry_supervisor_routes(ctx.index)
    ctx.retry_pm_frames(ctx.index)
    ctx.retry_assistant_frames(ctx.index)
    # Archive last: a review that arrived this round is archived this round,
    # and the archived-sid guard applies from the next dispatch on.
    ctx.prepare_archive_pass()
    close_loop_mod.archive_pass(ctx.index, failed=ctx.state.round_result.failed,
                                archive_thread=ctx.archive_thread,
                                summary=summary)
    summary["needs_resolved_closed"] = ctx.resolve_closed_needs(ctx.index)


def _write_index(ctx: RoundContext) -> None:
    """Finish the index in memory; the round saves it once (P7-2).

    The work lives in :func:`engine_parts.project_runtime.finish_index`, which
    owns the three things this step decides: whether the file may be written at
    all, which side tables to union back in, and what ``run_count`` may claim.
    """
    if not project_runtime_mod.finish_index(
            project_runtime_mod.SyncContext(store=ctx.store, now=ctx.now),
            ctx.index, round_result=ctx.state.round_result,
            meta={"mode": ctx.mode, "role": ctx.role,
                  "dispatch_enabled": ctx.dispatch_enabled}):
        ctx.skip_write_back()
        ctx.prep["index_writable"] = False


def _save_index(ctx: RoundContext) -> None:
    """Persist this round's index once, and the cursor beside it (P7-2)."""
    project_runtime_mod.save_index(
        project_runtime_mod.SyncContext(store=ctx.store, now=ctx.now),
        ctx.index, ctx.cursor)


def _run_close_reconcile(ctx: RoundContext) -> None:
    """Close-outs first, then the held-thread scans, then the second write.

    Close reconciliation runs last: the round's own archives are visible to it,
    and ``run_count`` is already incremented, so the two-round streak can only
    be advanced by a genuine next round.

    Close-outs run **first** and are the wider net (ISS-195): they end the rows
    of any thread whose Issue is closed, including the 93 measured rows that
    never reached a hold state. What survives them is genuinely open, so the
    held-thread scan below no longer re-checks ended work.
    """
    store = ctx.store
    summary = ctx.state.summary
    summary["closed_out"] = ctx.round_issue_closeouts(ctx.index)
    # A close-out that keeps failing is a fault with a consumer, not a log
    # line: ``fail_loud`` §2.3. Adding it to this round's health errors is what
    # makes ``degraded``/``last_error`` say so (SR 7365233141 ①).
    escalated = close_loop_mod.escalated_failures(summary["closed_out"])
    if escalated:
        summary["errors"].extend(escalated)
        ctx.mark_degraded()
    ctx.round_closed_threads(ctx.index)
    ctx.remind_release_timeouts(ctx.index)
    ctx.check_pm_stall(ctx.index)
    ctx.check_at_stall(ctx.index)
    if store.index_writable:
        # A read, not a write (P7-2): the merge keeps a concurrent operator's
        # change, and whatever this pass changed rides the single save the
        # round performs after it.
        needs.merge_into(ctx.index, store.load_index())


def _publish(ctx: RoundContext) -> None:
    """Log ``run.completed`` and publish this round's health line."""
    store = ctx.store
    state = ctx.state
    summary = state.summary
    round_result = state.round_result
    store.log_event({"type": "run.completed", "at": ctx.now(),
                     "round_seq": state.seq,
                     "round_complete": round_result.round_complete,
                     "processed": summary["processed"],
                     "needs_person": summary["needs_person"],
                     "external_actions": store.load_counters()
                     .get("external_actions", 0)})
    summary["external_actions"] = store.load_counters().get("external_actions", 0)
    summary["round_complete"] = round_result.round_complete
    summary["run_count"] = round_mod.run_count(ctx.index)
    health_errors = list(summary["errors"])
    allowlist_reload = ctx.prep.get("allowlist_reload") or ""
    if allowlist_reload:
        health_errors.append(f"allowlist kept previous copy: {allowlist_reload}")
    # ISS-79 F: the stream fault is a round-level reason, so it belongs in the
    # same health line as the other ones instead of living only on a private
    # attribute where a reader would never see it.
    stream_error = ctx.stream_error()
    if stream_error:
        health_errors.append(stream_error)
    # Snapshot first, then date a recovery across the two published ones;
    # see ``engine_parts.health_flag.publish_round_health``.
    ctx.publish_health("; ".join(health_errors), now=ctx.now(),
                       round_seq=state.seq, index=ctx.index)


def run_global_phase(ctx: RoundContext) -> dict:
    """Retries, archives and the write-back; decides whether the round counts.

    The archive pass **skips a thread whose read failed this round**: its state
    is partly read, so "nothing is waiting" is not a fact about it. A thread
    that failed is not archived, not closed, and not counted.

    **One write per round for the index (P7-2).** The close reconciliation used
    to merge and save a second time right after ``_write_index``. It now
    updates ``ctx.index`` in memory, and :func:`_save_once` decides whether the
    bytes actually changed: an unchanged index is not rewritten, a changed one
    is saved exactly once. The file is still read before the merge, because
    that read is what keeps a concurrent operator's change.
    """
    state = ctx.state
    summary = state.summary
    round_result = state.round_result
    summary["round_seq"] = state.seq
    summary["collection_complete"] = round_result.collection_complete
    summary["consumption_complete"] = round_result.consumption_complete
    if round_result.carry:
        summary["carry"] = round_mod.carry_remaining(round_result)
    if state.queue.refused:
        summary["backpressure"] = list(state.queue.refused)

    _run_passes(ctx)
    _write_index(ctx)
    _run_close_reconcile(ctx)
    _save_index(ctx)
    _publish(ctx)
    return summary
