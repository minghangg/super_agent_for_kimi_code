"""Deterministic fast path. No LLM, no network side effects in observe mode.

One round does: read allow-listed events -> dedupe against persisted cursors ->
triage with fixed rules -> update the local index -> *maybe* dispatch one
action. Dispatch is the single guarded exit: everything it can do is counted
in ``external_actions``, and while ``dispatch_enabled`` is False it does
nothing at all.

Routing a ``[QA]`` verdict::

    comment c on thread T
    | first line [WK:name]  -> delivery (matches the worker's assignment)
    | first line [QA]       -> ALWAYS event.agent.project_pm, never a worker,
    |                          and never the supervisor (#169). The frame
    |                          carries "第 N 次 QA" so the PM can stop after
    |                          the second return. The supervisor hears about
    |                          a release only from the PM verdict below.
    | first line [PM:TASK]  -> never a verdict: ignored, and one ``warn``
    |                          (``pm.task_book_conclusion``) when its own line
    |                          reads as a conclusion - a dispatch must not be
    |                          filed as an unreadable answer (ISS-85)
    |                          an escalation marker is the exception: it takes
    |                          the ``[PM]`` frame path, because a request for a
    |                          person must ring under either prefix (ISS-85 P1-2)
    | first line [PM]       -> three-state verdict, routed by state:
    |                          ready   -> event.agent.supervisor (release)
    |                          blocked -> the same frame, ``exception: true``
    |                          working -> no frame at all (silence)
    |                          unreadable / no coordinate -> treated as blocked
    | first line [AT]       -> three-state verdict of its **own** kind:
    |                          ready     -> event.agent.supervisor
    |                          questions -> the same frame with
    |                                       ``question_url`` (not an
    |                                       exception: a question is
    |                                       a stop, not a failure)
    |                          blocked   -> the same frame, ``exception: true``
    |                          unreadable / no coordinate -> treated as blocked
    + ordinary comment
       | waiting_review and a qa session is known -> send to qa
       | waiting_release / close_reconcile       -> logged, no route
       | a thread held there past ``engine.release_timeout_s`` -> supervisor
       | the thread belongs to a project         -> project_pm (slow path)
       + cross-project or unlisted               -> needs_person

A thread held in ``waiting_release``/``close_reconcile`` past
``engine.pm_stall_rounds`` rounds without a PM verdict gets one
``pm_stall`` exception frame **per hold** - the PM is told QA passed, and a
person is told the PM never answered. The default (15 rounds ≈ 15 min) sits
inside ``engine.release_timeout_s`` (1800s ≈ 30 rounds), so the two watchdogs
never fire on the same round. See
:func:`engine_parts.pm_frames.check_pm_stall`.

A release rings **once**, and the guard asks whether it has rung, not whether
a PM verdict exists right now: ``index["release_frames"]`` is keyed by the
delivery the frame judges (``release:<thread>:<delivery_cid>``). Since #169 the
**PM verdict is the only writer** - a QA pass defers to it - so the two-comments
case (QA pass, then the PM answer) produces one frame from one comment rather
than two comments racing one ledger. See
:func:`engine_parts.at_ledger.release_announced`.

A long-lived role's 完工 comment (scout, steward, auditor, reviewer, planner,
analyst) has **no Assignment**, so it can never match a delivery. Since #169 it
wakes the supervisor under its own frame kind (``assistant_delivery``) instead
of being filed as ``assignment.unmatched``. Worker and QA deliveries are
deliberately excluded: a worker delivery belongs to an Assignment, and a QA
verdict belongs to the PM.

``_dispatch`` refuses ``origin_role=qa`` with ``target_role=worker`` outright.
That gate covers **route decisions the engine makes itself**. It does not cover
a process that calls the session API on its own (``sess.py``, ``direct.send``),
a workbench script writing a comment, or ``_archive_one``, which runs after the
decision was made. Guarding the engine's decisions is not the same as
guarding authority - the boundary is stated here so nobody reads the gate as
more than it is.

A supervisor notice **is** consumed: ``decide_watch.py`` (ISS-55) subscribes to
``event.agent.supervisor`` and delivers ``payload.sid`` the text, with an
at-most-once ledger keyed by event fingerprint. ``event.agent.project_pm`` uses
the same leg and ledger, resolving the project PM before any ring injection.
So a frame sent here is a real delivery attempt, not a log line - an older
version of this docstring said the opposite and it was wrong.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import assignments as asg_mod
from . import flow as flow_mod
from . import (
    github_source,
    issuekey,
    needs,
    requirement_auth,
    session_ledger,
)
from .allowlist import ProjectAllowlist
from .engine_parts import archive as archive_mod
from .engine_parts import assembly as assembly_mod
from .engine_parts import assistant_delivery as asst_delivery_mod
from .engine_parts import at_ledger as at_ledger_mod
from .engine_parts import at_questions as at_questions_mod
from .engine_parts import at_routes as at_routes_mod
from .engine_parts import claims as walk_claims
from .engine_parts import close as close_mod
from .engine_parts import close_reconcile as close_reconcile_mod
from .engine_parts import closed_needs as closed_needs_mod
from .engine_parts import consume as consume_mod
from .engine_parts import context_builders as context_builders_mod
from .engine_parts import delivery as delivery_mod
from .engine_parts import dispatch_gate as dispatch_gate_mod
from .engine_parts import doctor_report as doctor_report_mod
from .engine_parts import envelope_routes, probes
from .engine_parts import health_flag as health_flag_mod
from .engine_parts import issue_round as issue_round_mod
from .engine_parts import issue_sessions as issue_sessions_mod
from .engine_parts import issue_state as issue_state_mod
from .engine_parts import orchestration as orchestration_mod
from .engine_parts import pause as read_pause_mod
from .engine_parts import person_queue as person_queue_mod
from .engine_parts import pm_frames as pm_frames_mod
from .engine_parts import pm_verdict as pm_verdict_mod
from .engine_parts import project_lookup as project_lookup_mod
from .engine_parts import project_runtime as project_runtime_mod
from .engine_parts import refusal_ledger as refusal_mod
from .engine_parts import release_reminder as release_reminder_mod
from .engine_parts import replay as replay_mod
from .engine_parts import requirement_events as requirement_events_mod
from .engine_parts import review_routes as review_routes_mod
from .engine_parts import role_sessions as role_sessions_mod
from .engine_parts import round as round_mod
from .engine_parts import route_retry as route_retry_mod
from .engine_parts import route_targets as route_targets_mod
from .engine_parts import session_keys as session_key_mod
from .engine_parts import session_round as session_round_mod
from .engine_parts import startup_recovery as startup_recovery_mod
from .engine_parts import status_report as status_report_mod
from .engine_parts import supervisor_failures as supervisor_failures_mod
from .engine_parts import supervisor_identity as supervisor_identity_mod
from .engine_parts import supervisor_route as supervisor_route_mod
from .engine_parts import triage as triage_mod
from .engine_parts import triage_batch as triage_batch_mod
from .engine_parts import watchdog as watchdog_mod
from .store import Store

OBSERVE = assembly_mod.OBSERVE

# Where a ``[QA]`` verdict may find the assignment it judges. Each extra state
# is an **exit** the verdict has to be able to reach, not a looser reading of
# one:
#
# * ``waiting_release`` - the archive pass may run before the verdict exists, so
#   a delivery fully on record can already sit there when its verdict arrives.
# * ``waiting_person`` - an unreadable conclusion (``可过``) parks the delivery
#   here. Without this state the later, correct ``通过`` found no candidate and
#   became ``review.unmatched``: E59 caused the state, E58 made it terminal.
#   Only a newer, readable verdict leaves it (see
#   ``assignments._verdict_after_person``), so an unreadable replay still
#   parks.
#
# ``close_reconcile`` stays out here: that state means the close-out was already
# judged unproven, so a pass there would contradict the evidence chain, and
# ``completed`` stays out for the same reason. ``_review_target`` adds it on its
# own (#210): this list says what a verdict may *move*, not where it may land.
#
# One definition, two importers: the tuple lives beside the PM verdict check
# that reads it (engine_parts/pm_verdict), and this alias keeps
# ``from super_agent.engine import REVIEW_TARGET_STATES`` working.
REVIEW_TARGET_STATES = pm_verdict_mod.REVIEW_TARGET_STATES

# A PM task book, dispatch or receipt says so on its first line: ``[PM:TASK]``.
# It is the same bracket and the same author as a verdict, and ``PM_PREFIX_RE``
# deliberately does **not** match it - there the character after ``PM`` is a
# colon, not a closing bracket. That is the whole point: the prefix states
# "this is a dispatch, not a state", so the engine never has to guess from the
# wording (#ISS-85).
#
# The spelling is matched generously - case, half- and full-width brackets, and
# both colons - because it is written by hand, and a prefix that only one
# spelling can use is a prefix half the dispatches will miss.
TASK_PREFIX_RE = triage_mod.TASK_PREFIX_RE

# A full session id: ``session_`` + a UUID. Anything shorter is a *truncated*
# id, and a truncated id can never be delivered to - the server answers 40401
# for it. The one copy lives in :mod:`super_agent.session_ledger`
# (``FULL_SID_RE``); this module reuses it instead of holding a second regex, so
# the shape cannot drift. Import direction is safe: ``session_ledger`` imports
# ``session_events``, and neither imports this module.
SID_RE = session_ledger.FULL_SID_RE


def _now() -> str:
    """ISO-8601 UTC to the second; ``probes.now`` is the only definition."""
    return probes.now()


def _now_ts() -> float:
    return time.time()


def _current_head() -> str:
    """Forwarder: :func:`engine_parts.probes.current_head`."""
    return probes.current_head()


def _head_problem() -> str:
    """Forwarder: :func:`engine_parts.probes.head_problem`."""
    return probes.head_problem()


def _code_version() -> tuple[str, bool | None]:
    """Forwarder: :func:`engine_parts.probes.code_version`."""
    return probes.code_version()


def _tail_events(path: Path, *, limit: int, max_bytes: int = 512 * 1024) -> list:
    """Forwarder: :func:`engine_parts.probes.tail_events`."""
    return probes.tail_events(path, limit=limit, max_bytes=max_bytes)


class Engine:
    # Refusal bookkeeping lives in ``engine_parts/refusal_ledger`` as plain
    # functions; these aliases keep the names every caller and test already
    # uses (``Engine.is_permanent_refusal``, ``Engine.PERMANENT_REFUSAL_PREFIXES``).
    PERMANENT_REFUSAL_PREFIXES = refusal_mod.PERMANENT_REFUSAL_PREFIXES
    REFUSED_RETRY_ROUNDS = refusal_mod.REFUSED_RETRY_ROUNDS
    REFUSED_REALERT_ROUNDS = refusal_mod.REFUSED_REALERT_ROUNDS
    REFUSED_RETRY_ROW = refusal_mod.REFUSED_RETRY_ROW
    is_permanent_refusal = staticmethod(refusal_mod.is_permanent_refusal)

    def __init__(self, cfg: dict, store: Store, source, bus=None, *, clock=_now_ts,
                 project_allowlist: ProjectAllowlist | None = None,
                 session_api=None):
        # Constructor order is the contract: the store first, because the
        # project allowlist's cache root asks for it lazily, then the values
        # the archive readers close over. The assembly itself lives in
        # :mod:`engine_parts.assembly` (P4-7) - see its docstring for the three
        # rules that must not change (mode decides the switch, the allowlist is
        # optional, every archive reader resolves at call time).
        self.cfg = cfg
        self._approval_verifier = requirement_auth.supervisor_verifier(cfg)
        self.store = store
        self.source = source
        self.session_api = session_api
        self.bus = bus
        self.clock = clock
        self.started_at = _now()
        self.code_commit, self.worktree_dirty = _code_version()
        self._bus_last_error = ""
        assembly_mod.apply_settings(self, assembly_mod.read_settings(cfg))
        self.projects = assembly_mod.build_projects(
            project_allowlist, cfg.get("engine") or {},
            store_root=lambda: self.store.root)
        assembly_mod.apply_state(self)
        self._archived = assembly_mod.build_archived_state(
            assembly_mod.archived_hooks(self, archive_mod.session_api_of))
        # Closed-only terminal memo (#134 step 5); see engine_parts/issue_state.
        self._closed_states = issue_state_mod.ClosedStates()

    # ------------------------------------------------------------ allowlist
    def allowlist_allows(self, issue: int | None, action: str | None) -> tuple[bool, str]:
        """Forwarder: :func:`engine_parts.project_lookup.allows`."""
        return project_lookup_mod.allows(
            self.projects, self._project_for, issue, action)

    def _thread_key(self, issue) -> str:
        """Qualified thread key for ``issue`` (falls back to the bare number)."""
        repo = str((self.cfg.get("github") or {}).get("repo") or "")
        if not issuekey.is_repo(repo):
            entry = self.projects.project(self._project_for(issue)) if self.projects else None
            repo = str((entry or {}).get("repo") or "")
        return issuekey.thread_key(repo, issue)

    def _project_for(self, issue) -> str | None:
        """Project that owns ``issue``; see :mod:`.engine_parts.project_lookup`."""
        if self.projects is None or self.projects.data is None:
            return None
        return project_lookup_mod.project_for(
            self.projects.data["projects"], issue,
            str((self.cfg.get("github") or {}).get("repo") or ""))

    def _flow_selection(self, issue) -> tuple[str, str]:
        """Forwarder: :func:`engine_parts.project_runtime.flow_selection`."""
        return project_runtime_mod.flow_selection(
            self.source, self.projects, issue, self._project_for(issue))

    def _at_mode(self, issue) -> bool:
        selected, _error = self._flow_selection(issue)
        return selected == flow_mod.AT

    _requirement_projection = staticmethod(requirement_events_mod.projection)

    def _requirement_context(self) -> requirement_events_mod.RequirementContext:
        """Forwarder: :func:`engine_parts.context_builders.requirement_context`."""
        return context_builders_mod.requirement_context(self)

    def _apply_requirement_comments(self, index: dict, thread: str,
                                    comments: list[dict],
                                    history_complete: bool = True) -> dict | None:
        """Forwarder: :func:`engine_parts.requirement_events.apply`."""
        return requirement_events_mod.apply(
            self._requirement_context(), index, thread, comments, history_complete)

    _requirement_current = staticmethod(requirement_events_mod.current)

    def _requirement_event_error(self, index: dict, thread: str, issue: int,
                                 comment: dict, assignment: dict | None = None) -> str:
        return requirement_events_mod.event_error(
            self._requirement_context(), index, thread, issue, comment, assignment)

    def _referenced_assignment(self, index: dict, thread: str, issue: int,
                               comment: dict, name: str = "") -> tuple[dict | None, str]:
        """Forwarder: :func:`engine_parts.requirement_events.referenced_assignment`."""
        return requirement_events_mod.referenced_assignment(
            self._requirement_context(), index, thread, issue, comment, name)

    def _sync_allowlist_issues(self, issue_numbers, summary: dict) -> dict:
        """Forwarder: :func:`engine_parts.project_runtime.sync_issues`."""
        repo = str((self.cfg.get("github") or {}).get("repo") or "")
        return project_runtime_mod.sync_issues(
            project_runtime_mod.SyncContext(store=self.store, now=_now),
            self.projects, self._project_for_repo(repo), issue_numbers, summary)

    # ------------------------------------------------------------------ health
    def _note_index_state(self) -> str:
        """Forwarder: see :func:`engine_parts.health_flag.note_index_state`."""
        return health_flag_mod.note_index_state(self, _now())

    def health_record(self, *, error: str = "", degraded: bool = False,
                      running: bool = True, phase: str = "",
                      index: dict | None = None) -> dict:
        """Forwarder: :func:`engine_parts.health_flag.record`."""
        return health_flag_mod.record(
            self, pid=os.getpid(), error=error, degraded=degraded,
            running=running, phase=phase, index=index)

    def _capture_bus_error(self) -> None:
        """Forwarder: :func:`engine_parts.health_flag.capture_bus_error`."""
        health_flag_mod.capture_bus_error(self)

    def write_health(self, *, error: str = "", degraded: bool = False,
                     running: bool = True, phase: str = "",
                     index: dict | None = None) -> dict:
        """Forwarder: :func:`engine_parts.health_flag.write_snapshot`."""
        return health_flag_mod.write_snapshot(
            self, pid=os.getpid(), code_version=_code_version, error=error,
            degraded=degraded, running=running, phase=phase, index=index)

    def _skip_write_back(self) -> None:
        """Forwarder: :func:`engine_parts.health_flag.skip_write_back`."""
        health_flag_mod.skip_write_back(self, _now())

    # ------------------------------------------------------------------ state
    def _cooldown_ok(self, issue_state: dict, kind: str, now: float) -> bool:
        return person_queue_mod.cooldown_ok(
            issue_state, kind, now, self.cooldown_s)

    def _mark_cooldown(self, issue_state: dict, kind: str, now: float) -> None:
        person_queue_mod.mark_cooldown(issue_state, kind, now)

    @staticmethod
    def _action_name(action: dict) -> str:
        """Forwarder: :func:`engine_parts.dispatch_gate.allowlist_action`."""
        return dispatch_gate_mod.allowlist_action(action)

    def _envelope_context(self) -> envelope_routes.EnvelopeContext:
        """Forwarder: :func:`engine_parts.context_builders.envelope_context`."""
        return context_builders_mod.envelope_context(self)

    def _envelope(self, thread: str, comment: dict, state: str) -> dict:
        """Forwarder: :func:`engine_parts.envelope_routes.build`."""
        return envelope_routes.build(self._envelope_context(), thread, comment, state)

    def _verified_role(self, thread: str, comment: dict) -> str:
        """Forwarder: :func:`engine_parts.role_sessions.verified_role`."""
        return role_sessions_mod.verified_role(
            role_sessions_mod.VerificationContext(
                pm=self._pm_verified, review=self._review_verified,
                at=self._at_verified, delivery=self._delivery_verified),
            thread, comment)

    def _delivery_verified(self, thread: str, comment: dict) -> bool:
        """Forwarder: :func:`engine_parts.role_sessions.worker_attributed`."""
        return role_sessions_mod.worker_attributed(
            self._issue_session_entry(thread).get("worker"), comment)

    def _record_envelope(self, thread: str, comment: dict, state: str) -> dict:
        """Forwarder: :func:`engine_parts.envelope_routes.record`."""
        return envelope_routes.record(self._envelope_context(), thread, comment, state)

    # ------------------------------------------------------------ qa routing
    def _session_map_problem(self, where: str, problem: str) -> None:
        """Forwarder: :func:`engine_parts.role_sessions.log_map_problem`.

        An unreadable map is a fault that must be observable, never folded into
        "nobody has a key" (#130 QA P1-3, addendum 2), so the row is written
        where the fault is discovered.
        """
        role_sessions_mod.log_map_problem(
            self.store.log_event, _now(), where, problem)

    def _role_session_context(self) -> role_sessions_mod.RoleSessionContext:
        """Forwarder: :func:`engine_parts.context_builders.role_session_context`."""
        return context_builders_mod.role_session_context(self)

    def _qa_session_keys(self, thread: str) -> set[str]:
        """Session keys that count as *this thread's* QA.

        Forwarder: :func:`engine_parts.role_sessions.qa_keys` - the explicit
        ledger binding unioned with live, random-tailed ``qa-*`` keys. An
        unreadable map keeps the explicit answer and reports the fault.
        """
        return role_sessions_mod.qa_keys(
            self._role_session_context(), thread).as_set()

    def _review_verified(self, thread: str, comment: dict) -> bool:
        """Forwarder: :func:`engine_parts.role_sessions.attributed`."""
        return role_sessions_mod.attributed(self._qa_session_keys(thread), comment)

    def _thread_scopes(self, thread: str) -> set[str]:
        """The names a key of ``thread`` may be scoped by (lower case).

        Forwarder: :func:`engine_parts.role_sessions.thread_scopes` - the
        repository's short name and the allowlist project that lists the issue.
        """
        return role_sessions_mod.thread_scopes(self._role_session_context(), thread)

    def _pm_session_keys(self, thread: str) -> set[str]:
        """Session keys that count as *this thread's* PM.

        Forwarder: :func:`engine_parts.role_sessions.pm_keys` - the explicit
        ledger binding unioned with ``pm-*`` keys that carry a random tail and
        this thread's scope, still live.
        """
        return role_sessions_mod.pm_keys(
            self._role_session_context(), thread).as_set()

    def _pm_verified(self, thread: str, comment: dict) -> bool:
        """Forwarder: :func:`engine_parts.role_sessions.attributed`."""
        return role_sessions_mod.attributed(self._pm_session_keys(thread), comment)

    def _escalation_from_supervisor(self, index: dict | None,
                                    comment: dict) -> bool:
        """Would this escalation frame ring the session that wrote it?

        Forwarder: the decision - key, map, comparison - and the rule that every
        unknown rings rather than skips live in
        :func:`engine_parts.session_keys.host_escalation_is_self_authored`.
        """
        return session_key_mod.host_escalation_is_self_authored(
            self, index, comment)

    # ------------------------------------------------------------- at routing
    def _at_session_keys(self, thread: str) -> set[str]:
        """Session keys that count as *this thread's* AT.

        Forwarder: :func:`engine_parts.role_sessions.at_keys` - the explicit
        ledger binding unioned with live, random-tailed ``at-*`` keys, minus an
        archived bound session and any key the server reports archived.
        """
        return role_sessions_mod.at_keys(
            self._role_session_context(), thread).as_set()

    def _at_sid(self, thread: str) -> str:
        """The AT session a questionnaire answer is sent back to, or ``""``.

        Forwarder: :func:`engine_parts.role_sessions.at_sid`. Only this
        thread's own ``issue_sessions.json[thread]["at"]`` binding counts, and
        an archived session is no recipient: a wrong or closed recipient is the
        one failure a person cannot see.
        """
        return role_sessions_mod.at_sid(self._role_session_context(), thread)

    def _at_verified(self, thread: str, comment: dict) -> bool:
        """Forwarder: :func:`engine_parts.role_sessions.attributed`."""
        return role_sessions_mod.attributed(self._at_session_keys(thread), comment)

    def _supervisor_verified(self, comment: dict) -> bool:
        return self._approval_verifier(comment)

    def _pm_target(self, thread: str, issue: int) -> dict:
        """Forwarder: :func:`engine_parts.route_targets.pm_target`."""
        return route_targets_mod.pm_target(
            route_targets_mod.PmTargetContext(
                issue_session_entry=self._issue_session_entry,
                project_for_repo=self._project_for_repo,
                project_for=self._project_for, session_map=self._session_map,
                log_event=self.store.log_event, now=_now),
            thread, issue)

    def _review_target(self, index: dict, thread: str, issue: int,
                       comment: dict) -> tuple[dict | None, str]:
        """Forwarder: :func:`engine_parts.route_targets.review_target`."""
        return route_targets_mod.review_target(
            route_targets_mod.ReviewTargetContext(
                at_mode=self._at_mode,
                referenced_assignment=self._referenced_assignment),
            index, thread, issue, comment)

    def _route_action(self, thread: str, issue: int, cid, payload: dict,
                      event: str, *, target_role: str, origin_role: str,
                      assignment_id: str) -> dict:
        """A dispatch record whose id is the route key, not a hash.

        Forwarder: :func:`engine_parts.at_ledger.route_action`.
        """
        return at_ledger_mod.route_action(
            thread, issue, cid, payload, event, target_role=target_role,
            origin_role=origin_role, assignment_id=assignment_id)


    def _retry_routes(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.route_retry.retry_routes`."""
        return route_retry_mod.host_retry_routes(
            self, _now, issue_state_mod.host_state(self, _now), index)

    def _supersede_route(self, index: dict, thread: str, cid, base: str) -> None:
        """Forwarder: :func:`engine_parts.route_retry.supersede_route`."""
        route_retry_mod.supersede_route(
            self.store, index, thread, cid, base, now=_now)

    # ------------------------------------------------------ supervisor routes
    def _sup_eligible(self, review: dict, record: dict | None) -> bool:
        """Does this verdict want the supervisor told?

        Forwarder: :func:`engine_parts.delivery.sup_eligible` - the stored
        ``sup_eligible`` is the decision snapshot a retry must trust.
        """
        return delivery_mod.sup_eligible(review, record)

    def _undecidable(self, thread: str, cid, sup_key: str) -> None:
        """Forwarder: :func:`engine_parts.supervisor_route.undecidable`."""
        supervisor_route_mod.undecidable(self, thread, cid, sup_key, _now)

    # The one row a malformed supervisor sid produces, once (see
    # ``_note_malformed_supervisor_sid``). It is the doctor's input: without it
    # every frame to the supervisor is refused and nothing says why.
    SUPERVISOR_SID_MALFORMED_ROW = supervisor_identity_mod.SUPERVISOR_SID_MALFORMED_ROW

    def _note_malformed_supervisor_sid(self, index: dict | None, sid: str) -> None:
        """Forwarder: :func:`engine_parts.supervisor_route.note_malformed_sid`."""
        supervisor_route_mod.note_malformed_sid(self, index, sid, _now)

    def _supervisor_sid(self, index: dict | None = None) -> str:
        """Forwarder: :func:`engine_parts.supervisor_route.supervisor_sid`."""
        return supervisor_route_mod.supervisor_sid(self, index, _now)

    def _route_supervisor(self, index: dict, thread: str, issue: int,
                          comment: dict, review: dict, sup_key: str,
                          sup_base: str) -> dict:
        """Forwarder: :func:`engine_parts.supervisor_route.route_supervisor`."""
        return supervisor_route_mod.route_supervisor(
            supervisor_route_mod.route_context(self, _now),
            index, thread, issue, comment, review, sup_key, sup_base)

    def _supervisor_failure_context(self) -> supervisor_failures_mod.SupervisorFailureContext:
        """Forwarder: :func:`engine_parts.context_builders.supervisor_failure_context`."""
        return context_builders_mod.supervisor_failure_context(self, _now)

    def _route_pm_delivery_failure(self, index: dict, thread: str, issue: int,
                                   cid: int, target: dict) -> dict:
        """Forwarder: :func:`engine_parts.supervisor_failures.pm_delivery_failure`."""
        return supervisor_failures_mod.pm_delivery_failure(
            self._supervisor_failure_context(), index, thread, issue, cid, target)

    def _note_undeliverable(self, index: dict, thread: str, comment_id,
                            detail: str, *, issue=None, to="supervisor",
                            assignment: str = "", once_key: str = "") -> None:
        """Forwarder: :func:`engine_parts.supervisor_failures.note_undeliverable`."""
        supervisor_failures_mod.note_undeliverable(
            self._supervisor_failure_context(), index, thread, comment_id, detail,
            issue=issue, to=to, assignment=assignment, once_key=once_key)

    def _note_skipped(self, index: dict, assignment: str, thread: str,
                      comment_id, detail: str) -> None:
        """Forwarder: :func:`engine_parts.supervisor_failures.note_skipped`."""
        supervisor_failures_mod.note_skipped(
            self._supervisor_failure_context(), index, assignment, thread,
            comment_id, detail)

    def _retry_supervisor_routes(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.supervisor_route.retry_supervisor_routes`."""
        return supervisor_route_mod.retry_supervisor_routes(
            supervisor_route_mod.retry_context(self, _now), index)

    # --------------------------------------------------------- pm verdicts
    # Plain functions over an explicit context (engine_parts/pm_verdict); these
    # forwarders keep the call surface every test already uses.
    def _pm_context(self) -> pm_verdict_mod.PmContext:
        """Forwarder: :func:`engine_parts.context_builders.pm_context`."""
        return context_builders_mod.pm_context(self, _now)

    def _pm_verdict(self, index: dict, thread: str) -> dict | None:
        """The PM verdict recorded for ``thread``, if any.

        Forwarder: :func:`engine_parts.pm_verdict.pm_verdict`.
        """
        return pm_verdict_mod.pm_verdict(index, thread)

    def _pm_verdict_ahead(self, index: dict, thread: str) -> bool:
        """Forwarder: :func:`engine_parts.pm_verdict.pm_verdict_ahead`.

        The batch window is round state (``_pm_pending``), so it is read at
        call time rather than captured in the context.
        """
        return pm_verdict_mod.pm_verdict_ahead(index, thread, self._pm_pending)

    def _pm_answered(self, index: dict, thread: str) -> bool:
        """Forwarder: :func:`engine_parts.pm_frames.pm_answered`.

        The two sources (the signed ledger, then the unsigned ``needs_person``
        rows) and why ``pm.stall`` is excluded by name are explained there.
        """
        return pm_frames_mod.pm_answered(self._pm_frame_context(), index, thread)


    # --------------------------------------------------------- at verdicts
    def _at_verdict(self, index: dict, thread: str) -> dict | None:
        """Forwarder: :func:`engine_parts.at_ledger.verdict`."""
        return at_ledger_mod.verdict(index, thread)

    def _record_at_verdict(self, index: dict, thread: str, verdict: dict,
                           cid) -> dict:
        """Forwarder: :func:`engine_parts.at_ledger.record`, the AT book.

        Two books, never one: ``pm_verdicts`` is neither read nor written there,
        and ``pm_stall`` is left alone - an AT answer that reset the PM watchdog
        would hide a PM that never spoke.
        """
        return at_ledger_mod.record(index, thread, verdict, cid, now=_now())

    @staticmethod
    def _at_frame_key(thread: str, cid) -> str:
        """``at:<thread>:<cid>`` - the AT frame's one-shot key.

        Forwarder: :func:`engine_parts.at_ledger.frame_key`.
        """
        return at_ledger_mod.frame_key(thread, cid)

    def _at_announced(self, index: dict, thread: str, cid) -> dict | None:
        """The AT frame already sent for this comment, or ``None``."""
        return at_ledger_mod.announced(index, thread, cid)

    def _mark_at_frame(self, index: dict, thread: str, cid, *, kind: str) -> dict:
        """Record that this AT comment's frame landed - after it landed."""
        return at_ledger_mod.mark_frame(index, thread, cid, kind=kind, now=_now())

    # ------------------------------------------------------------ at routes
    # Plain functions over an explicit context (engine_parts/at_routes); these
    # forwarders keep the call surface every test already uses.

    def _on_at_verdict(self, index: dict, thread: str, issue: int,
                       comment: dict, verdict: dict) -> tuple[str, str]:
        return at_routes_mod.on_at_verdict(
            context_builders_mod.at_context(self, _now), index, thread, issue,
            comment, verdict)

    def _route_at_frame(self, index: dict, thread: str, issue: int,
                        comment: dict, verdict: dict, *, exception: bool,
                        kind: str, reason: str = "", question_url: str = "",
                        action_key: str = "", body_text: str = "") -> dict:
        return at_routes_mod.route_at_frame(
            context_builders_mod.at_context(self, _now), index, thread, issue,
            comment, verdict,
            exception=exception, kind=kind, reason=reason,
            question_url=question_url, action_key=action_key,
            body_text=body_text)

    def _check_at_stall(self, index: dict) -> int:
        return at_routes_mod.check_at_stall(
            context_builders_mod.at_context(self, _now), index)

    def _at_question_url(self, thread: str, issue: int, cid,
                         verdict: dict) -> str:
        """Forwarder: :func:`engine_parts.at_questions.host_file_safely`."""
        return at_questions_mod.host_file_safely(
            self, _now, thread, issue, cid, verdict)

    # ------------------------------------------------------- release identity
    # The release ledger shares ``release_frames`` with the AT frames, so its
    # reader and writer live beside them in engine_parts/at_ledger.
    def _release_key(self, index: dict, thread: str, cid,
                     declared: int | None = None) -> str:
        """Forwarder: :func:`engine_parts.at_ledger.release_key`.

        The identity is the **delivery** the frame judges, found through the
        assignment the judged comment belongs to - never the round and never
        the newest delivery on the thread (the rework case).
        """
        return at_ledger_mod.release_key(index, thread, cid, declared,
                                         delivery_for=self._release_delivery)

    def _release_delivery(self, index: dict, thread: str, cid,
                          declared: int | None = None) -> int:
        """The release id's delivery, with the one-shot unlinked row.

        Direct call into :func:`engine_parts.delivery.delivery_or_event`; kept
        as a method because the three ledger readers take it as a callable.
        """
        return delivery_mod.release_delivery_for(
            delivery_mod.ReleaseSeams(store=self.store, now=_now,
                                      missed=self._release_key_missed),
            index, thread, cid, declared)

    def _release_announced(self, index: dict, thread: str, cid,
                           declared: int | None = None) -> dict | None:
        """Forwarder: :func:`engine_parts.at_ledger.release_announced`.

        An **event** ledger, not a state question: "has this release already
        rung?" - the verdict arrives a round later than the QA pass, so a state
        question would answer "no" twice and ring twice.
        """
        return at_ledger_mod.release_announced(
            index, thread, cid, declared, delivery_for=self._release_delivery)

    def _mark_release(self, index: dict, thread: str, cid, *,
                      source: str, comment_id, declared: int | None = None) -> dict:
        """Forwarder: :func:`engine_parts.at_ledger.mark_release`.

        Written **after** the frame landed: a crash in between must leave the
        ledger unwritten so the next round retries, not lose the release.
        """
        return at_ledger_mod.mark_release(
            index, thread, cid, source=source, comment_id=comment_id,
            declared=declared, delivery_for=self._release_delivery, now=_now())

    def _record_pm_verdict(self, index: dict, thread: str, verdict: dict,
                           cid) -> dict:
        """Commit the verdict to the thread ledger, newest comment wins.

        Forwarder: :func:`engine_parts.at_ledger.record` with the PM table, so
        the two books share one shape and keep separate names.
        """
        return at_ledger_mod.record(index, thread, verdict, cid, now=_now(),
                                    table="pm_verdicts", stall="pm_stall")

    def _on_pm_verdict(self, index: dict, thread: str, issue: int,
                       comment: dict, verdict: dict) -> tuple[str, str]:
        """Forwarder: :func:`engine_parts.pm_verdict.on_pm_verdict`.

        The four answers - ``working`` (silent), ``blocked`` (exception),
        ``ready`` (release frame) and unreadable (treated as blocked) - and the
        rule that a PM answered and dropped is the failure nobody can see are
        stated there, beside the code that applies them.
        """
        return pm_verdict_mod.on_pm_verdict(
            self._pm_context(), index, thread, issue, comment, verdict)

    def _settle_frame(self, index: dict, thread: str, issue, cid,
                      result: dict, *, exception: bool, reason: str,
                      verdict: dict | None, state: str,
                      key: str = "") -> tuple[str, str]:
        """Forwarder: :func:`engine_parts.pm_verdict.settle_frame`.

        Three outcomes and no fourth: a confirmed send records the release, an
        unconfirmed one leaves a row for a person, and a dispatch that never
        happened is left to the retry pass.
        """
        return pm_verdict_mod.host_settle_frame(
            self, _now, index, thread, issue, cid, result,
            exception=exception, reason=reason, verdict=verdict, state=state,
            key=key)

    @staticmethod
    def _walk_covers_cursor(walked, cursor: int) -> bool:
        """Did this walk prove every row above ``cursor`` is present?

        Forwarder: the rule lives in :mod:`super_agent.engine_parts.claims`
        (ISS-128 L1). The name stays so no test or caller changes.
        """
        return walk_claims.walk_covers_cursor(walked, cursor)

    def _pause_read(self, index: dict, key: str, issue: int, cursor: int,
                    rows: int, max_pages: int, summary: dict) -> None:
        """Mark the issue as read-paused until a person lifts it (ISS-128 L1).

        Forwarder: the record shape and its dedupe live in
        :func:`engine_parts.pause.pause_read`; the two side effects this class
        owns - ``needs_person`` dedupe and the event log - are passed in.
        """
        read_pause_mod.pause_read(index, key, issue, cursor, rows, max_pages, summary,
                          append=self._append_needs_person,
                          log=self.store.log_event)

    def rebuild_issue(self, thread, reason: str, *, collected=None,
                      index: dict | None = None,
                      cursor: dict | None = None) -> dict:
        """Rebuild one thread from the full listing, **without moving the cursor**.

        Forwarder: :func:`engine_parts.replay.rebuild_issue` owns the rule - the
        cursor is written only after the walk reached page 1 *and* its page
        intervals form one unbroken run, and a round's copy is left to the
        round's own write-back (#130 QA P0-2/P0-3). ``index``/``cursor`` are
        that round's copies; without them this is a standalone repair.
        """
        return replay_mod.rebuild_issue(
            self._replay_context(), self.source, thread, reason,
            collected=collected, index=index, cursor=cursor)

    def resume_read(self, issue, *, by: str = "", max_pages: int | None = None,
                    detail: str = "") -> dict:
        """Forwarder: :func:`engine_parts.pause.resume`."""
        return read_pause_mod.resume(
            read_pause_mod.ResumeContext(store=self.store, now=_now),
            issue, by=by, max_pages=max_pages, detail=detail)

    @staticmethod
    def _clear_read_pause_surface(index: dict, key: str, *, by: str = "") -> None:
        """Put the issue back in the queue state the pause took it out of.

        Forwarder: :func:`engine_parts.pause.clear_surface`.
        """
        read_pause_mod.clear_surface(index, key, by=by, mark=needs.mark)

    def _append_needs_person(self, index: dict, thread: str, row: dict) -> bool:
        """Forwarder: :func:`engine_parts.person_queue.append`."""
        return person_queue_mod.append(index, thread, row, now=_now)

    def _file_needs_person(self, index: dict, key: str, issue: int, cid,
                           reason: str, rec: dict, summary: dict) -> bool:
        """Forwarder: :func:`engine_parts.person_queue.file`."""
        return person_queue_mod.file(
            person_queue_mod.PersonQueueContext(
                store=self.store, clock=self.clock, cooldown_s=self.cooldown_s,
                dispatch=self._dispatch, now=_now, append=self._append_needs_person),
            index, key, issue, cid, reason, rec, summary)

    def _pm_row_exists(self, index: dict, thread: str, cid) -> bool:
        """Forwarder: :func:`engine_parts.person_queue.row_exists`."""
        return person_queue_mod.row_exists(index, thread, cid)

    def _pm_needs_person(self, index: dict, thread: str, cid, reason: str,
                         detail: str, verdict: dict | None = None) -> None:
        """Forwarder: :func:`engine_parts.person_queue.pm_row`."""
        person_queue_mod.pm_row(index, thread, cid, reason, detail, now=_now)

    # ----------------------------------------------------------- pm frames
    # Plain functions over an explicit context (engine_parts/pm_frames); the
    # forwarders below keep the call surface every test already uses.
    def _pm_frame_context(self) -> pm_frames_mod.PmFrameContext:
        """Forwarder: :func:`engine_parts.context_builders.pm_frame_context`."""
        return context_builders_mod.pm_frame_context(self, _now)

    def _route_pm_frame(self, index: dict, thread: str, issue: int,
                        comment: dict, verdict: dict, *, exception: bool,
                        reason: str = "", action_key: str = "",
                        body_text: str = "") -> dict:
        """Forwarder: :func:`engine_parts.pm_frames.route_pm_frame`.

        Snapshot first, dispatch second, one attempt counter per action key -
        the order that loses one send on a crash and never the decision.
        """
        return pm_frames_mod.route_pm_frame(
            self._pm_frame_context(), index, thread, issue, comment, verdict,
            exception=exception, reason=reason, action_key=action_key,
            body_text=body_text)

    def _retry_pm_frames(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.pm_frames.retry_pm_frames`.

        The candidate rules are in :func:`retry.pm_frame_plan`; the two side
        effects a retry must not invent (dispatch, release ledger) are passed in
        as the settle seam, so a re-send is a **first** delivery.
        """
        return pm_frames_mod.retry_pm_frames(
            self._pm_frame_context(), index, settle=self._settle_frame)

    def _check_pm_stall(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.pm_frames.check_pm_stall`.

        One exception frame per hold, counted by round, in ``pm_stall`` - never
        ``at_stall``, because two silences over two questions are two facts.
        """
        return pm_frames_mod.check_pm_stall(self._pm_frame_context(), index)

    def _question_answered(self, thread: str, comment_id) -> bool:
        """Forwarder: :func:`engine_parts.at_questions.answered`."""
        return at_questions_mod.answered(self.store.root, thread, comment_id)

    def _at_needs_answer(self, index: dict, thread: str, at_entry: dict) -> bool:
        """Forwarder: :func:`engine_parts.at_routes.needs_answer`."""
        return at_routes_mod.needs_answer(
            context_builders_mod.at_context(self, _now), index, thread,
                                          at_entry)

    # ------------------------------------------------------- at stall watchdog
    # -------------------------------------------------- release-time reminders
    def _fire_stall(self, index: dict, thread: str, *, issue, comment_id,
                    seq: int, table: str, entry: dict, kind: str,
                    assignment: str, body_text: str, row_reason: str,
                    row_detail: str) -> dict:
        """Forwarder: :func:`engine_parts.watchdog.host_fire_stall`."""
        return watchdog_mod.host_fire_stall(
            self, _now, index, thread, issue=issue, comment_id=comment_id,
            seq=seq, table=table, entry=entry, kind=kind,
            assignment=assignment, body_text=body_text,
            row_reason=row_reason, row_detail=row_detail)

    def _release_start(self, index: dict, thread: str, assignment: dict) -> str:
        """Forwarder: :func:`engine_parts.watchdog.release_start`."""
        return watchdog_mod.release_start(index, thread, assignment)

    def _remind_release_timeouts(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.release_reminder.host_scan`."""
        return release_reminder_mod.host_scan(
            self, _now, issue_state_mod.host_state(self, _now), index)

    # --------------------------------------------------------------- dispatch
    def _dispatch(self, action: dict, *, reuse_action_id: str | None = None) -> dict:
        """The only exit to the outside world.

        The gates, the attempt identity and the outbox ledger live in
        :func:`engine_parts.dispatch_gate.dispatch`, so the order that is the
        contract (gates -> allowlist -> ``prepared`` -> counter -> call ->
        ``done``/``uncertain``) reads in one place. The context is built here,
        per call, so an instance-level override (``engine._sid_archived = ...``,
        ``engine.dispatch_enabled``) is still what runs - which is why this is
        the one host seam the route modules receive rather than a direct call.
        """
        return dispatch_gate_mod.dispatch(
            context_builders_mod.dispatch_context(self, _now), action,
            reuse_action_id=reuse_action_id)

    # ------------------------------------------------------- assignments (ISS-20)
    def _load_issue_sessions(self) -> dict:
        """Direct call: :func:`engine_parts.issue_sessions.load_ledger`.

        Kept as a method because three context builders receive it as a
        callable and a test replaces it at the instance level.
        """
        return issue_sessions_mod.load_ledger(self.cfg)

    def _issue_session_keys(self, thread: str) -> list[str]:
        """Forwarder: :func:`engine_parts.issue_sessions.candidate_keys`."""
        return issue_sessions_mod.candidate_keys(
            thread, project_for_repo=self._project_for_repo,
            project_for=self._project_for)

    def _project_for_repo(self, repo: str) -> str | None:
        """Forwarder: :func:`engine_parts.issue_sessions.project_for_repo`."""
        return issue_sessions_mod.project_for_repo(self.projects, repo)

    def _issue_session_entry(self, thread: str) -> dict:
        """Forwarder: :func:`engine_parts.issue_sessions.issue_session_entry`."""
        return issue_sessions_mod.issue_session_entry(
            issue_sessions_mod.IssueSessionContext(
                load_ledger=self._load_issue_sessions,
                candidate_keys=self._issue_session_keys),
            thread)

    def _sync_assignments(self, index: dict, thread: str, issue: int) -> dict:
        """Create/refresh assignments for ``thread`` from the session stream.

        Forwarder: the decision chain lives in
        :func:`engine_parts.issue_round.sync_assignments`. The stream is the
        source of truth; ``issue_sessions.json`` only cross-checks it. When the
        stream cannot be read this refuses to create anything and marks the
        engine degraded - an empty loop that looks healthy is the one outcome
        this must never produce.
        """
        return issue_round_mod.sync_assignments(
            self._assignment_context(), index, thread, issue)

    def _assignment_context(self) -> issue_round_mod.AssignmentContext:
        """Forwarder: :func:`engine_parts.context_builders.assignment_context`."""
        return context_builders_mod.assignment_context(self, _now)

    def _mark_assignments_unreadable(self, detail: str) -> None:
        """Forwarder: :func:`engine_parts.issue_round.mark_assignments_unreadable`."""
        issue_round_mod.mark_assignments_unreadable(self, detail)

    def _record_waiting_review(self, assignment: dict) -> dict:
        """Forwarder: :func:`engine_parts.delivery.record_waiting_review`."""
        return delivery_mod.record_waiting_review(self.store, assignment, now=_now)

    def _on_delivery(self, index: dict, thread: str, issue: int, comment: dict,
                     delivery: dict, summary: dict) -> tuple[str, str]:
        """Forwarder: :func:`engine_parts.delivery.on_delivery`."""
        return delivery_mod.on_delivery(
            delivery_mod.DeliveryContext(
                store=self.store, at_mode=self._at_mode,
                referenced_assignment=self._referenced_assignment,
                route_assistant_delivery=self._route_assistant_delivery,
                record_waiting_review=self._record_waiting_review, now=_now),
            index, thread, issue, comment, delivery, summary)

    def _assistant_context(self) -> asst_delivery_mod.AssistantContext:
        """Forwarder: :func:`engine_parts.context_builders.assistant_context`."""
        return context_builders_mod.assistant_context(self, _now)

    def _route_assistant_delivery(self, index: dict, thread: str, issue: int,
                                  comment: dict, delivery: dict) -> dict:
        """Forwarder: :func:`engine_parts.assistant_delivery.route`."""
        return asst_delivery_mod.route(
            self._assistant_context(), index, thread, issue, comment, delivery)

    def _retry_assistant_frames(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.assistant_delivery.retry`."""
        return asst_delivery_mod.retry(self._assistant_context(), index)

    # ------------------------------------------------------------- archive (C7)
    def _sid_archived(self, sid: str) -> bool:
        """Forwarder: :meth:`engine_parts.archived_state.ArchivedState.sid_archived`."""
        return self._archived.sid_archived(sid)

    def _note_archived_refusal(self, sid: str, action: dict) -> None:
        """Forwarder: :meth:`engine_parts.archived_state.ArchivedState.note_refusal`.

        The dispatch gate's seam: one ``dispatch.archived_sid`` row per refusal
        identity, however many rounds keep refusing it (#84).
        """
        self._archived.note_refusal(sid, action)

    def _note_action_success(self, at: str) -> None:
        """Forwarder: :func:`engine_parts.health_flag.note_action_success`."""
        health_flag_mod.note_action_success(self, at)

    def _archived_stream(self):
        """Forwarder: :func:`engine_parts.session_round.archived_stream`."""
        return session_round_mod.archived_stream(self)

    @property
    def _probe_fault(self) -> str:
        return self._archived.fault

    @property
    def _probe_fatal(self) -> bool:
        return self._archived.fatal

    def archive_thread(self, thread: str, index: dict | None = None) -> dict:
        """Archive a thread's delivered rows, idempotently.

        Forwarder: :func:`engine_parts.close_reconcile.archive_thread` holds the
        pass and takes the callables it needs. Success moves a row to
        ``waiting_release``, never ``completed`` - that needs the close
        reconciliation's two rounds.
        """
        return close_reconcile_mod.archive_thread(
            self._close_context(), thread, index)

    def _archive_pass(self) -> archive_mod.ArchivePass:
        """Forwarder: the pass wired from this engine's pieces."""
        return close_reconcile_mod.archive_pass(self._close_context())

    def _archive_one(self, sid: str) -> tuple[bool, str]:
        """Forwarder: :func:`engine_parts.close_reconcile.archive_one`."""
        return close_reconcile_mod.archive_one(
            sid, session_api=lambda: archive_mod.session_api_of(self))

    def _read_back_archived(self, sid: str) -> bool:
        """Forwarder: :func:`engine_parts.close_reconcile.read_back`."""
        return close_reconcile_mod.read_back(
            lambda: archive_mod.session_api_of(self), sid)

    def _mark_blocked(self, rec: dict, reason: str, *, cid=None) -> None:
        """Block one row: ``cid`` is ``None`` only before a delivery was acted on."""
        asg_mod.mark_blocked(rec, reason, cid=cid, at=_now())


    # ------------------------------------------------- close reconciliation
    def _close_context(self) -> close_reconcile_mod.CloseContext:
        """Forwarder: :func:`engine_parts.context_builders.close_context`."""
        return context_builders_mod.close_context(self, _now)

    def _binding_roles(self, thread: str) -> list[str]:
        """Forwarder: :func:`engine_parts.close_reconcile.binding_roles`."""
        return close_reconcile_mod.binding_roles(
            thread, load_ledger=self._load_issue_sessions,
            keys_of=self._issue_session_keys)

    def _running_tasks(self, sid: str):
        """Forwarder: :func:`engine_parts.close_reconcile.running_tasks`."""
        return close_reconcile_mod.running_tasks(sid)

    def close_conditions(self, thread: str, index: dict) -> dict:
        """The four conditions that make a closed thread provable.

        Forwarder: :func:`engine_parts.close_reconcile.close_conditions`. Every
        answer is a live read, so two rounds saying "archived" are two
        independent observations.
        """
        return close_reconcile_mod.close_conditions(
            self._close_context(), thread, index)

    def _close_blocked_reason(self, snapshot: dict) -> str:
        return close_mod.blocked_reason(snapshot)

    def _cycle_start(self, rec: dict) -> str:
        return close_mod.cycle_start(rec, _now())

    def _reconcile_thread(self, index: dict, thread: str) -> dict:
        """One observation of one held thread; the record lives in the index."""
        return close_reconcile_mod.reconcile_thread(
            self._close_context(), index, thread)

    def _round_closed_threads(self, index: dict) -> list[dict]:
        """Reconcile held releases; close-outs ran first, so these are still open."""
        return close_reconcile_mod.round_closed_threads(
            self._close_context(), index)

    def _round_issue_closeouts(self, index: dict) -> list[dict]:
        """End the rows of every thread whose Issue is closed (ISS-195).

        Forwarder: :func:`engine_parts.close_reconcile.round_issue_closeouts`.
        The trigger is the Issue's own state through the memo (only ``closed``
        is remembered), so a reopened Issue re-enters and no row is ended on a
        guess.
        """
        return close_reconcile_mod.round_issue_closeouts(
            self._close_context(), index)

    def reconcile_close(self, thread: str, index: dict | None = None) -> dict:
        """Close a thread: every assignment completed, then reconcile the stream.

        Forwarder: the decision is :func:`engine_parts.close_loop.reconcile_close`,
        which refuses while any assignment is unfinished and records the report
        as ``thread.reconciled`` either way.
        """
        index = index if index is not None else self.store.load_index()
        return close_reconcile_mod.reconcile_close(
            self._close_context(), thread, index)

    # ------------------------------------------------------------------- round
    def run_once(self) -> dict:
        """One round. ``cli once`` and every iteration of ``cli run`` use this."""
        return self.run_round()

    def recover(self) -> dict:
        """Forwarder: :func:`engine_parts.startup_recovery.recover`."""
        return startup_recovery_mod.recover(
            startup_recovery_mod.RecoveryContext(
                store=self.store, projects=self.projects, now=_now,
                mark_recovered=lambda: setattr(self, "_recovered", True)))

    def startup(self, probe=None) -> dict:
        """Forwarder: :func:`engine_parts.startup_recovery.startup`."""
        return startup_recovery_mod.startup(
            startup_recovery_mod.StartupContext(
                store=self.store, now=_now, recover=self.recover,
                replay_prepared=self.replay_prepared,
                reconcile_uncertain=self.reconcile_uncertain,
                write_health=self.write_health),
            probe)

    def _prepared_requirement_error(self, rec: dict) -> str:
        """Forwarder: :func:`engine_parts.requirement_events.prepared_error`."""
        return requirement_events_mod.prepared_error(
            requirement_events_mod.PreparedContext(
                flow_selection=self._flow_selection,
                load_index=self.store.load_index, thread_key=self._thread_key,
                requirement_current=self._requirement_current),
            rec)

    def replay_prepared(self) -> list[dict]:
        """Replay only actions recorded as ``prepared`` (certain not to have run).

        Forwarder: :func:`engine_parts.replay.replay_prepared`. Each replay
        reuses the exact record key (``reuse_action_id``): the attempt already
        exists, so it must not fork a second attempt id.
        """
        return replay_mod.replay_prepared(self._replay_context())

    def reconcile_uncertain(self, probe=None) -> list[dict]:
        """Check each uncertain action against the remote side. Never resends.

        Forwarder: :func:`engine_parts.replay.reconcile_uncertain`. ``probe``
        answers ``found`` or the record waits for a person; the action is never
        re-issued from here.
        """
        return replay_mod.reconcile_uncertain(self._replay_context(), probe)

    def _resolve_closed_needs(self, index: dict) -> int:
        """Forwarder: :func:`engine_parts.closed_needs.host_context`."""
        return closed_needs_mod.resolve_closed(
            closed_needs_mod.host_context(
                self, _now, issue_state_mod.host_state(self, _now)),
            index)

    # ------------------------------------------------------------------- round
    # The three phases live in ``engine_parts.orchestration``; these methods
    # are the public entry points and build the context that carries the state.
    def _round_context(self, *, index: dict | None = None,
                       cursor: dict | None = None,
                       state: round_mod.RoundState | None = None,
                       prep: dict | None = None) -> orchestration_mod.RoundContext:
        """Forwarder: :func:`engine_parts.context_builders.round_context`."""
        return context_builders_mod.round_context(
            self, _now, index=index, cursor=cursor, state=state, prep=prep)

    # ------------------------------------------------------- refusal ledger
    # Plain functions over an explicit context (engine_parts/refusal_ledger);
    # these forwarders keep the call surface every test already uses.
    def _refusal_context(self) -> refusal_mod.RefusalContext:
        """Forwarder: :func:`engine_parts.context_builders.refusal_context`."""
        return context_builders_mod.refusal_context(self)

    def _route_refused_review(self, index: dict, thread: str, issue: int,
                              assignment: dict, cid: int, review: dict,
                              reason: str) -> dict:
        return refusal_mod.route_refused_review(
            self._refusal_context(), index, thread, issue, assignment, cid,
            review, reason)

    def _note_refused_after_hold(self, index: dict, assignment: dict,
                                 thread: str, cid: int, review: dict,
                                 moved: dict) -> None:
        return refusal_mod.note_refused_after_hold(
            self._refusal_context(), index, assignment, thread, cid, review,
            moved)

    def _clear_refused(self, index: dict, thread: str,
                       *, comment_id=None) -> int:
        return refusal_mod.clear_refused(
            self._refusal_context(), index, thread, comment_id=comment_id)

    def _count_route_refusal(self, index: dict, route: dict, thread: str,
                             cid, result: dict | None = None) -> None:
        return refusal_mod.count_route_refusal(
            self._refusal_context(), index, route, thread, cid, result)

    _round_token = staticmethod(refusal_mod.round_token)
    _clear_route_refusal = staticmethod(refusal_mod.clear_route_refusal)

    # ------------------------------------------------------------ review routes
    # Plain functions over an explicit context (engine_parts/review_routes);
    # these forwarders keep the call surface every test already uses.
    def _review_context(self) -> review_routes_mod.ReviewContext:
        """Forwarder: :func:`engine_parts.context_builders.review_context`."""
        return context_builders_mod.review_context(self)

    def _route_review(self, index: dict, thread: str, issue: int, comment: dict,
                      review: dict, *, log_unverified: bool = True,
                      qa_round: int = 0) -> dict:
        return review_routes_mod.route_review(
            self._review_context(), index, thread, issue, comment, review,
            log_unverified=log_unverified, qa_round=qa_round)

    def _maybe_arbitrate_review(self, index: dict, thread: str, issue: int,
                                comment: dict, assignment: dict) -> None:
        return review_routes_mod.maybe_arbitrate_review(
            self._review_context(), index, thread, issue, comment, assignment)

    def _on_review(self, index: dict, thread: str, issue: int, comment: dict,
                   review: dict, summary: dict) -> str:
        return review_routes_mod.on_review(
            self._review_context(), index, thread, issue, comment, review,
            summary)

    def _reset_round_flags(self) -> None:
        """Forwarder: :func:`engine_parts.health_flag.reset_round_flags`."""
        health_flag_mod.reset_round_flags(self)

    def _reset_round_caches(self) -> None:
        """Forwarder: :func:`engine_parts.round.reset_round_caches`."""
        round_mod.reset_round_caches(self)

    def _set_round_state(self, state: round_mod.RoundState) -> None:
        self._round_state = state

    def _set_live_issues(self, issues: set) -> None:
        self._live_issues = issues

    def _mark_degraded(self) -> None:
        """Forwarder: :func:`engine_parts.health_flag.mark_degraded`."""
        health_flag_mod.mark_degraded(self)

    def _prepare_archive_pass(self) -> None:
        self._archived.snapshot = None

    def _publish_round_health(self, error_text: str, *, now: str,
                              round_seq=None, index: dict | None = None) -> dict:
        """Forwarder: :func:`engine_parts.health_flag.publish_round_health`."""
        return health_flag_mod.publish_round_health(
            self, error_text, now=now, round_seq=round_seq, index=index)

    def run_round(self) -> dict:
        """One round = ``begin_round`` → ``run_issue_phase`` → ``run_global_phase``.

        Kept as a wrapper so every caller (``cli once``, ``cli run``, the tests
        that monkeypatch the round) keeps one entry point.
        """
        index, cursor, state, prep = self.begin_round()
        self.run_issue_phase(index, cursor, state, prep)
        return self.run_global_phase(index, cursor, state, prep)

    def begin_round(self) -> tuple[dict, dict, round_mod.RoundState, dict]:
        """Forwarder: :func:`engine_parts.orchestration.begin_round`."""
        ctx = orchestration_mod.begin_round(self._round_context())
        return ctx.index, ctx.cursor, ctx.state, ctx.prep

    def run_issue_phase(self, index: dict, cursor: dict,
                        state: round_mod.RoundState, prep: dict) -> None:
        """Forwarder: :func:`engine_parts.orchestration.run_issue_phase`."""
        orchestration_mod.run_issue_phase(
            self._round_context(index=index, cursor=cursor, state=state,
                                prep=prep))

    def run_global_phase(self, index: dict, cursor: dict,
                         state: round_mod.RoundState, prep: dict) -> dict:
        """Forwarder: :func:`engine_parts.orchestration.run_global_phase`."""
        return orchestration_mod.run_global_phase(
            self._round_context(index=index, cursor=cursor, state=state,
                                prep=prep))
    def _note_collected(self, thread: str, batch, cursor_before: int,
                        fresh, summary: dict, index: dict | None = None,
                        cursor: dict | None = None) -> bool:
        """Forwarder: the six decisions live in :mod:`engine_parts.consume`."""
        return consume_mod.note_collected(self, thread, batch, cursor_before,
                                          fresh, summary, index=index,
                                          cursor=cursor)

    def _note_consumed(self, thread: str, consumed) -> None:
        """Forwarder: batch and cursor prefix move together (see ``consume``)."""
        consume_mod.note_consumed(self, thread, consumed)

    def _save_requirement_projection(self, index: dict, key: str) -> None:
        """Forwarder: :func:`engine_parts.requirement_events.save_projection`."""
        requirement_events_mod.save_projection(self.store, index, key, _now)

    def _requirement_index(self) -> dict:
        """The live ``requirements`` block of the index (loaded, never cached)."""
        return self.store.load_index().get("requirements") or {}

    def _round_issue(self, issue: int, index: dict, cursor: dict,
                     max_comments: int, summary: dict,
                     max_pages: int = 10) -> None:
        """One issue: flow gate, read, requirement gate, consumption.

        Forwarder: the chain and its ordering rules live in
        :mod:`engine_parts.issue_round`. The flow gate comes first because a
        conflicting or switched flow must stop this issue before a single
        comment is triaged: the branch decides what the comments mean, so
        reading them under the wrong one would attach them to the wrong state
        machine.
        """
        issue_round_mod.run_issue(
            self._issue_context(), issue, index, cursor, max_comments, summary,
            max_pages)

    def _issue_context(self) -> issue_round_mod.IssueContext:
        """Forwarder: :func:`engine_parts.context_builders.issue_context`."""
        return context_builders_mod.issue_context(self, _now)

    def _drain_queue(self, key: str, summary: dict) -> None:
        """Forwarder: the queue release lives in :mod:`engine_parts.consume`."""
        consume_mod.drain_queue(self, key, summary)

    def _triage_batch(self, index: dict, issue: int, key: str, rec: dict,
                      fresh, *, accepted: bool, summary: dict) -> int:
        """Forwarder: the loop lives in :mod:`engine_parts.triage_batch`."""
        return triage_batch_mod.triage_batch(
            self, index, issue, key, rec, fresh, accepted=accepted,
            summary=summary)

    def _clear_probe_fault(self) -> None:
        """Forwarder: :func:`engine_parts.round.clear_probe_fault`."""
        round_mod.clear_probe_fault(self)

    def _flow_gate(self, issue: int, index: dict, key: str, rec: dict,
                   summary: dict) -> bool:
        """Forwarder: :func:`engine_parts.issue_round.flow_gate`."""
        return issue_round_mod.flow_gate(
            self._issue_context(), issue, index, key, rec, summary)

    def _advance_cursor(self, key: str, cursor: dict, cur: int, fresh) -> None:
        """Forwarder: the prefix rule lives in :meth:`consume.advance_cursor`."""
        consume_mod.advance_cursor(self, key, cursor, cur, fresh)

    # ------------------------------------------------------------- status/doctor
    def status(self, *, outbox: bool = False, all: bool = False) -> dict:
        """Items that need a person. ``outbox=True`` adds the outbox layer.

        Forwarder: the report is :func:`engine_parts.status_report.status`, a
        pure read of the index and the outbox (the dismissal timestamps stay
        distinct there). ``mode`` is passed in because it is host state.
        """
        return status_report_mod.status(self.store, mode=self.mode,
                                        outbox=outbox, all=all)

    def doctor(self) -> dict:
        """Forwarder: :func:`engine_parts.doctor_report.report`."""
        return doctor_report_mod.report(doctor_report_mod.DoctorContext(
            store=self.store, cfg=self.cfg, source=self.source, bus=self.bus,
            projects=self.projects, mode=self.mode, process=self._check_process,
            tail_events=_tail_events,
            malformed_sid_row=self.SUPERVISOR_SID_MALFORMED_ROW))

    # ------------------------------------------------------ doctor sub-checks
    def _check_process(self) -> tuple:
        """Forwarder: :func:`engine_parts.doctor.process`.

        Nothing is injected that the module can read itself; ``current_head`` is
        passed because a test patches the engine-level name.
        """
        return doctor_report_mod.process(self.store, current_head=_current_head,
                                         head_problem=_head_problem,
                                         tz=self.cfg.get("display_tz"))

    # ------------------------------------------------------ session truth (ISS-27)
    def _session_stream(self) -> tuple[Path, Path]:
        """Forwarder: :func:`engine_parts.session_round.resolve_paths`.

        Raises :class:`session_events.SessionStreamNotConfigured` when the config
        declares no stream: an undeclared stream is a configured state, not a
        fault. Never guessed from the working directory (ISS-79).
        """
        return session_round_mod.resolve_paths(self)

    def _note_stream_state(self) -> str:
        """Forwarder: :func:`engine_parts.session_round.note_stream_state`."""
        return session_round_mod.note_stream_state(self, _now)

    def _session_map(self, path: Path | None = None) -> tuple[dict, str]:
        """Forwarder: :func:`engine_parts.session_round.session_map`."""
        return session_round_mod.session_map(self, path)

    def _session_state(self) -> dict:
        """Forwarder: :func:`engine_parts.session_round.session_state`."""
        return session_round_mod.session_state(self)

    def replay_sessions(self, at: str | None = None) -> dict:
        """Rebuild ``sid -> (role, issue, assignment, profile)`` as of ``at``.

        Forwarder: :func:`engine_parts.session_round.replay_sessions`. Read-only -
        the engine's own ``events.jsonl`` is a different stream.
        """
        return session_round_mod.replay_sessions(self, at)

    def reconcile_sessions(self, at: str | None = None,
                           server_sids: set[str] | None = None) -> dict:
        """Forwarder: :func:`engine_parts.session_round.reconcile_sessions`."""
        return session_round_mod.reconcile_sessions(self, at, server_sids)

    # -------------------------------------------------------------------- replay
    def _replay_context(self) -> replay_mod.ReplayContext:
        """Forwarder: :func:`engine_parts.context_builders.replay_context`."""
        return context_builders_mod.replay_context(self, _now)

    def replay(self, issue: int) -> dict:
        """Rebuild one issue's index entry from the source. Read-only.

        Forwarder: the rebuild is :func:`engine_parts.replay.replay`. The cursor
        gap is read after the save, so one rebuilt thread cannot hide the rest
        (#87 P0-2).
        """
        return replay_mod.replay(self._replay_context(), self.source, issue)


def build_engine(cfg: dict, store: Store, bus=None, *, source=None) -> Engine:
    """``source`` overrides the configured backend (``status`` needs none)."""
    if source is None:
        try:
            source = github_source.build(cfg)
        except Exception as exc:  # noqa: BLE001  report as a failed check, never crash
            source = github_source.BrokenSource(f"{type(exc).__name__}: {exc}")
    return Engine(cfg, store, source, bus)
