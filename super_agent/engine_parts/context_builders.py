"""Where each routing context is assembled: one seam per host member, per call.

Every context the engine's route modules take is built the same way - a
frozen dataclass of values plus callables, with every callable looked up on the
host at call time so an instance-level override still wins. That shape was
spread over sixteen methods on ``Engine``; this module owns it so each route
decision is readable without the wiring in the way.

Input: the host (``Engine``) and a ``now`` callable. The clock is passed in
rather than imported so ``engine._now`` stays patchable at its own module.

Output: the context dataclass the caller names. Failure: none - a context
binding decides nothing, it only hands the host's own seams to the module that
does.
"""
from __future__ import annotations

from collections.abc import Callable

from .. import session_events
from . import assistant_delivery as asst_delivery_mod
from . import at_routes as at_routes_mod
from . import close_reconcile as close_reconcile_mod
from . import dispatch_gate as dispatch_gate_mod
from . import envelope_routes
from . import issue_round as issue_round_mod
from . import issue_state as issue_state_mod
from . import orchestration as orchestration_mod
from . import pm_frames as pm_frames_mod
from . import pm_verdict as pm_verdict_mod
from . import refusal_ledger as refusal_mod
from . import replay as replay_mod
from . import requirement_events as requirement_events_mod
from . import review_routes as review_routes_mod
from . import role_sessions as role_sessions_mod
from . import round as round_mod
from . import supervisor_failures as supervisor_failures_mod
from . import triage as triage_mod


def requirement_context(host) -> requirement_events_mod.RequirementContext:
    """Bind attribution and flow seams per call (an override still wins)."""
    return requirement_events_mod.RequirementContext(
        at_verified=host._at_verified,
        supervisor_verified=host._supervisor_verified,
        at_mode=host._at_mode)


def envelope_context(host) -> envelope_routes.EnvelopeContext:
    """Bind identity and project readers at call time."""
    return envelope_routes.EnvelopeContext(
        store=host.store, verified_role=host._verified_role,
        project_for=host._project_for)


def role_session_context(host) -> role_sessions_mod.RoleSessionContext:
    """Bind one seam per host member, per call (a test override wins).

    ``live_archived`` is the server read-back the AT key table applies only
    when a session API is configured. The switch is read per call, and the
    read-back stays lazy - ``host._archived`` is touched when a key is
    checked, exactly where the inline reader touched it, so a missing
    archive state is not hidden by this binding.
    """
    has_api = getattr(host, "session_api", None) is not None
    return role_sessions_mod.RoleSessionContext(
        load_issue_sessions=host._load_issue_sessions,
        issue_session_entry=host._issue_session_entry,
        session_map=host._session_map,
        session_state=host._session_state,
        log_problem=host._session_map_problem,
        scopes=host._thread_scopes,
        project_for_repo=host._project_for_repo,
        project_for=host._project_for,
        sid_archived=host._sid_archived,
        live_archived=((lambda sid: host._archived.live_archived(sid))
                       if has_api else None))


def supervisor_failure_context(
        host, now: Callable[[], str]
) -> supervisor_failures_mod.SupervisorFailureContext:
    """Bind failure seams per call so instance-level overrides still run."""
    return supervisor_failures_mod.SupervisorFailureContext(
        store=host.store, noticed=host._sup_notice_logged,
        supervisor_sid=host._supervisor_sid,
        note_undeliverable=host._note_undeliverable,
        route_action=host._route_action, dispatch=host._dispatch, now=now)


def pm_context(host, now: Callable[[], str]) -> pm_verdict_mod.PmContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return pm_verdict_mod.PmContext(
        store=host.store, cfg=host.cfg, now=now,
        at_mode=host._at_mode,
        pm_verified=host._pm_verified,
        escalation_marker=lambda body, first_line_only=True: (
            triage_mod.escalation_marker(body, host.markers,
                                        first_line_only=first_line_only)),
        escalation_from_supervisor=host._escalation_from_supervisor,
        pm_needs_person=host._pm_needs_person,
        record_verdict=host._record_pm_verdict,
        route_pm_frame=host._route_pm_frame,
        note_undeliverable=host._note_undeliverable,
        mark_release=host._mark_release,
        release_announced=host._release_announced,
        requirement_event_error=host._requirement_event_error)


def at_context(host, now: Callable[[], str]) -> at_routes_mod.AtContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return at_routes_mod.AtContext(
        store=host.store, cfg=host.cfg,
        at_verified=host._at_verified,
        pm_needs_person=host._pm_needs_person,
        at_mode=host._at_mode,
        requirement_current=host._requirement_current,
        record_verdict=host._record_at_verdict,
        frame_key=host._at_frame_key,
        announced=host._at_announced,
        mark_frame=host._mark_at_frame,
        question_url=host._at_question_url,
        route_at_frame=host._route_at_frame,
        note_undeliverable=host._note_undeliverable,
        supervisor_sid=host._supervisor_sid,
        route_action=host._route_action,
        dispatch=host._dispatch,
        clear_route_refusal=host._clear_route_refusal,
        count_route_refusal=host._count_route_refusal,
        load_issue_sessions=host._load_issue_sessions,
        thread_key=host._thread_key,
        at_needs_answer=host._at_needs_answer,
        fire_stall=host._fire_stall,
        source=host.source,
        live=lambda: getattr(host, "_live_issues", set()),
        issue_state=issue_state_mod.host_state(host, now),
        at_sid=host._at_sid,
        question_answered=host._question_answered)


def pm_frame_context(host, now: Callable[[], str]
                     ) -> pm_frames_mod.PmFrameContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return pm_frames_mod.PmFrameContext(
        store=host.store, cfg=host.cfg, now=now,
        supervisor_sid=host._supervisor_sid,
        route_action=host._route_action,
        dispatch=host._dispatch,
        note_undeliverable=host._note_undeliverable,
        clear_route_refusal=host._clear_route_refusal,
        count_route_refusal=host._count_route_refusal,
        issue_state=issue_state_mod.host_state(host, now),
        pm_answered=host._pm_answered,
        pm_pending=lambda: host._pm_pending,
        fire_stall=host._fire_stall)


def dispatch_context(host, now: Callable[[], str]
                     ) -> dispatch_gate_mod.DispatchContext:
    """Bind the store, the switch and one seam per host member, per call."""
    return dispatch_gate_mod.DispatchContext(
        store=host.store, now=now,
        dispatch_enabled=host.dispatch_enabled, mode=host.mode,
        allowlist_allows=host.allowlist_allows,
        action_name=host._action_name,
        sid_archived=host._sid_archived,
        note_refusal=host._note_archived_refusal,
        bus=host.bus,
        note_success=host._note_action_success)


def assignment_context(host, now: Callable[[], str]
                       ) -> issue_round_mod.AssignmentContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return issue_round_mod.AssignmentContext(
        store=host.store, now=now, session_stream=host._session_stream,
        sid_archived=host._sid_archived,
        load_issue_sessions=host._load_issue_sessions,
        at_mode=host._at_mode,
        requirement_current=host._requirement_current,
        at_sid=host._at_sid,
        append_needs_person=host._append_needs_person,
        mark_assignments_unreadable=host._mark_assignments_unreadable)


def assistant_context(host, now: Callable[[], str]
                      ) -> asst_delivery_mod.AssistantContext:
    """Bind the long-lived-role delivery seams at call time."""
    return asst_delivery_mod.AssistantContext(
        store=host.store, dispatch=host._dispatch,
        note_undeliverable=host._note_undeliverable, now=now)


def close_context(host, now: Callable[[], str]
                  ) -> close_reconcile_mod.CloseContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return close_reconcile_mod.CloseContext(
        store=host.store, cfg=host.cfg, now=now,
        issue_state=issue_state_mod.host_state(host, now),
        binding_roles=host._binding_roles,
        running_tasks=host._running_tasks, read_back=host._read_back_archived,
        archive_one=host._archive_one, mark_blocked=host._mark_blocked,
        clear_refused=host._clear_refused,
        session_stream=host._session_stream,
        reconcile_stream=session_events.reconcile,
        conditions=host.close_conditions, reconcile=host._reconcile_thread)


def round_context(host, now: Callable[[], str], *,
                  index: dict | None = None,
                  cursor: dict | None = None,
                  state: round_mod.RoundState | None = None,
                  prep: dict | None = None) -> orchestration_mod.RoundContext:
    """Build this round's context: values, plus one seam per host member.

    The seams are bound here, at call time, so an instance-level override
    (``engine._round_issue = ...`` in a test) is still what the phase runs.
    :mod:`engine_parts.orchestration` never reads the host.
    """
    return orchestration_mod.RoundContext(
        store=host.store, cfg=host.cfg, source=host.source,
        mode=host.mode, role=host.role,
        dispatch_enabled=host.dispatch_enabled, now=now,
        projects=host.projects,
        reset_round_flags=host._reset_round_flags,
        reset_round_caches=host._reset_round_caches,
        note_index_state=host._note_index_state,
        note_stream_state=host._note_stream_state,
        stream_error=lambda: host._stream_error,
        supervisor_sid=host._supervisor_sid,
        set_round_state=host._set_round_state,
        set_live_issues=host._set_live_issues,
        mark_degraded=host._mark_degraded,
        publish_health=host._publish_round_health,
        skip_write_back=host._skip_write_back,
        sync_allowlist_issues=host._sync_allowlist_issues,
        thread_key=host._thread_key,
        run_issue=host._round_issue,
        retry_routes=host._retry_routes,
        retry_supervisor_routes=host._retry_supervisor_routes,
        retry_pm_frames=host._retry_pm_frames,
        retry_assistant_frames=host._retry_assistant_frames,
        archive_thread=host.archive_thread,
        prepare_archive_pass=host._prepare_archive_pass,
        resolve_closed_needs=host._resolve_closed_needs,
        round_issue_closeouts=host._round_issue_closeouts,
        round_closed_threads=host._round_closed_threads,
        remind_release_timeouts=host._remind_release_timeouts,
        check_pm_stall=host._check_pm_stall,
        check_at_stall=host._check_at_stall,
        index=index if index is not None else {},
        cursor=cursor if cursor is not None else {}, state=state,
        prep=prep if prep is not None else {})


def refusal_context(host) -> refusal_mod.RefusalContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return refusal_mod.RefusalContext(
        store=host.store, pm_target=host._pm_target,
        route_pm_delivery_failure=host._route_pm_delivery_failure,
        append_needs_person=host._append_needs_person,
        dispatch=host._dispatch, route_action=host._route_action,
        route_refused_review=host._route_refused_review)


def review_context(host) -> review_routes_mod.ReviewContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return review_routes_mod.ReviewContext(
        store=host.store, pm_target=host._pm_target,
        review_verified=host._review_verified,
        undecidable=host._undecidable, sup_eligible=host._sup_eligible,
        note_undeliverable=host._note_undeliverable,
        route_pm_delivery_failure=host._route_pm_delivery_failure,
        append_needs_person=host._append_needs_person,
        dispatch=host._dispatch, route_action=host._route_action,
        count_route_refusal=host._count_route_refusal,
        clear_route_refusal=host._clear_route_refusal,
        route_pm_frame=host._route_pm_frame,
        review_target=host._review_target,
        clear_refused=host._clear_refused,
        note_refused_after_hold=host._note_refused_after_hold,
        route_review=host._route_review,
        arbitrate_review=host._maybe_arbitrate_review)


def issue_context(host, now: Callable[[], str]
                  ) -> issue_round_mod.IssueContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return issue_round_mod.IssueContext(
        store=host.store, cfg=host.cfg, source=host.source, now=now,
        thread_key=host._thread_key,
        flow_selection=host._flow_selection, at_mode=host._at_mode,
        pause_read=host._pause_read, note_collected=host._note_collected,
        advance_cursor=host._advance_cursor, drain_queue=host._drain_queue,
        append_needs_person=host._append_needs_person,
        apply_requirement_comments=host._apply_requirement_comments,
        save_requirement_projection=host._save_requirement_projection,
        sync_assignments=host._sync_assignments,
        triage_batch=host._triage_batch,
        probe_fault=lambda: host._probe_fault,
        probe_fatal=lambda: host._probe_fatal,
        clear_probe_fault=host._clear_probe_fault)


def replay_context(host, now: Callable[[], str]) -> replay_mod.ReplayContext:
    """Bind one seam per host member, at call time (a test override wins)."""
    return replay_mod.ReplayContext(
        store=host.store, cfg=host.cfg, now=now,
        thread_key=host._thread_key,
        triage=triage_mod.host_triage(host, now),
        prepared_requirement_error=host._prepared_requirement_error,
        dispatch=host._dispatch,
        pause_read=host._pause_read,
        append_needs_person=host._append_needs_person,
        block_cursor=round_mod.host_block_cursor(host))


__all__ = [
    "assignment_context", "assistant_context", "at_context", "close_context",
    "dispatch_context", "envelope_context", "issue_context", "pm_context",
    "pm_frame_context", "refusal_context", "replay_context",
    "requirement_context", "review_context", "role_session_context",
    "round_context", "supervisor_failure_context",
]
