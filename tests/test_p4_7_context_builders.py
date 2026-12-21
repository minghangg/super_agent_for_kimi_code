"""Public-input tests for the extracted context builders.

Each builder only binds the host's own seams into a frozen dataclass, so the
tests drive a stand-in host and check two properties that a move must not lose:
every seam comes from the host (an instance-level override still wins), and the
clock is the one the caller passes in (``engine._now`` stays patchable).
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import context_builders as builders

NOW = "2026-12-09T00:00:00+00:00"


class Archived:
    def __init__(self):
        self.calls = []

    def live_archived(self, sid):
        self.calls.append(sid)
        return sid == "archived"


class Host:
    """A stand-in for ``Engine``: every attribute the builders touch."""

    def __init__(self, *, session_api=None):
        self.store = object()
        self.cfg = {"display_tz": "Asia/Shanghai"}
        self.source = object()
        self.projects = object()
        self.bus = object()
        self.mode = "live"
        self.role = "supervisor"
        self.dispatch_enabled = False
        self.session_api = session_api
        self._archived = Archived()
        self._pm_pending = {"thread": 1}
        self._stream_error = ""
        self._sup_notice_logged = set()
        # Identity comparison needs each seam to be a distinct object.
        for name in (
            "_at_verified", "_supervisor_verified", "_at_mode",
            "_verified_role", "_project_for", "_load_issue_sessions",
            "_issue_session_entry", "_session_map", "_session_state",
            "_session_map_problem", "_thread_scopes", "_project_for_repo",
            "_sid_archived", "_supervisor_sid", "_note_undeliverable",
            "_route_action", "_dispatch", "_pm_verified",
            "_escalation_marker", "_escalation_from_supervisor",
            "_pm_needs_person", "_record_pm_verdict", "_route_pm_frame",
            "_mark_release", "_release_announced", "_requirement_event_error",
            "_requirement_current", "_record_at_verdict", "_at_frame_key",
            "_at_announced", "_mark_at_frame", "_at_question_url",
            "_route_at_frame", "_clear_route_refusal", "_count_route_refusal",
            "_thread_key", "_at_needs_answer", "_fire_stall",
            "_issue_state", "_pm_answered", "_note_archived_refusal",
            "_action_name", "_note_action_success", "_session_stream",
            "_at_sid", "_append_needs_person",
            "_mark_assignments_unreadable", "_binding_roles", "_running_tasks",
            "_read_back_archived", "_archive_one", "_mark_blocked",
            "_clear_refused", "_reconcile_thread", "_prepare_archive_pass",
            "_resolve_closed_needs", "_round_issue_closeouts",
            "_round_closed_threads", "_remind_release_timeouts",
            "_check_pm_stall", "_check_at_stall", "_reset_round_flags",
            "_reset_round_caches", "_note_index_state", "_note_stream_state",
            "_set_round_state", "_set_live_issues", "_mark_degraded",
            "_publish_round_health", "_skip_write_back",
            "_sync_allowlist_issues", "_round_issue", "_retry_routes",
            "_retry_supervisor_routes", "_retry_pm_frames",
            "_retry_assistant_frames", "_pm_target",
            "_route_pm_delivery_failure", "_route_refused_review",
            "_review_verified", "_undecidable", "_sup_eligible",
            "_review_target", "_note_refused_after_hold", "_route_review",
            "_maybe_arbitrate_review", "_flow_selection", "_pause_read",
            "_note_collected", "_advance_cursor", "_drain_queue",
            "_apply_requirement_comments", "_save_requirement_projection",
            "_sync_assignments", "_triage_batch", "_clear_probe_fault",
            "_prepared_requirement_error", "_block_cursor",
        ):
            setattr(self, name, object())

    def allowlist_allows(self, issue, action):
        return True, ""

    def archive_thread(self, thread, index=None):
        return {}

    def close_conditions(self, thread, index):
        return {}

    _probe_fault = ""
    _probe_fatal = False


class SeamsComeFromTheHost(unittest.TestCase):
    def test_pm_context_binds_the_host_seams_and_clock(self):
        host = Host()
        ctx = builders.pm_context(host, lambda: NOW)
        self.assertIs(ctx.store, host.store)
        self.assertIs(ctx.pm_verified, host._pm_verified)
        self.assertIs(ctx.route_pm_frame, host._route_pm_frame)
        self.assertEqual(ctx.now(), NOW)

    def test_review_context_keeps_the_late_bound_arbitrator(self):
        host = Host()
        ctx = builders.review_context(host)
        self.assertIs(ctx.arbitrate_review, host._maybe_arbitrate_review)
        self.assertIs(ctx.pm_target, host._pm_target)

    def test_round_context_binds_the_phase_seams(self):
        host = Host()
        ctx = builders.round_context(host, lambda: NOW, index={"i": 1})
        self.assertIs(ctx.run_issue, host._round_issue)
        self.assertIs(ctx.thread_key, host._thread_key)
        self.assertEqual(ctx.index, {"i": 1})
        self.assertEqual(ctx.now(), NOW)

    def test_issue_context_defaults_probe_seams_to_the_host(self):
        host = Host()
        host._probe_fault = "boom"
        ctx = builders.issue_context(host, lambda: NOW)
        self.assertEqual(ctx.probe_fault(), "boom")
        self.assertFalse(ctx.probe_fatal())


class DefaultsAreTheOldInlineBehaviour(unittest.TestCase):
    def test_round_context_empty_maps_by_default(self):
        ctx = builders.round_context(Host(), lambda: NOW)
        self.assertEqual(ctx.index, {})
        self.assertEqual(ctx.cursor, {})
        self.assertEqual(ctx.prep, {})
        self.assertIsNone(ctx.state)

    def test_pm_frame_context_keeps_the_pending_window_lazy(self):
        host = Host()
        ctx = builders.pm_frame_context(host, lambda: NOW)
        host._pm_pending = {"later": 2}
        self.assertEqual(ctx.pm_pending(), {"later": 2})


class LiveArchivedOnlyWhenAnApiExists(unittest.TestCase):
    def test_no_api_means_no_read_back_seam(self):
        host = Host(session_api=None)
        ctx = builders.role_session_context(host)
        self.assertIsNone(ctx.live_archived)
        self.assertIs(ctx.session_map, host._session_map)

    def test_api_means_the_seam_reads_the_archive_state(self):
        host = Host(session_api=object())
        ctx = builders.role_session_context(host)
        self.assertEqual(ctx.live_archived("archived"), True)
        self.assertEqual(ctx.live_archived("live"), False)
        self.assertEqual(host._archived.calls, ["archived", "live"])

    def test_a_test_override_still_wins(self):
        host = Host()

        def replacement(sid):
            return True

        host._session_map = replacement
        self.assertIs(builders.role_session_context(host).session_map, replacement)


if __name__ == "__main__":
    unittest.main()
