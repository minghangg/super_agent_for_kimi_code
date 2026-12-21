"""L1 tests for :func:`super_agent.health_projection.project`.

The projection is the only place a status page's verdict is decided, so every
case pins one way a running engine can look dead, one way a healthy one can
look broken, or one way the output can stop being publishable:

* a healthy engine is alive, ready and not degraded;
* a dead pid, a missing field, a bool/float pid are all "not a pid";
* 78 minutes without progress is stale even though the pid exists;
* an optional port conflict degrades without killing the engine, and still
  makes ``ready`` false;
* a fatal source error outranks an optional one in ``last_error``;
* a clean stop is not degraded and not alive;
* a bad timestamp is "time unknown", which is degraded, not "fresh";
* the liveness facts a page needs to tell dead from stalled from stopped are
  published too (``process_alive``, ``heartbeat_fresh``, ``last_loop_age_s``);
* the snapshot's own ``degraded``/``last_error`` is a fault this judge reads,
  not a field a second surface has to re-check;
* the output is exactly :data:`OUTPUT_FIELDS`, JSON-serialisable, and carries
  no config or token field even when the input does.

Run: ``python -m pytest tests/test_health_projection.py -n 8 -q``
"""
from __future__ import annotations

import json
import time
import unittest

from super_agent import health_projection as projection

NOW = 1_800_000_000.0

#: A snapshot that reads healthy unless a field is overridden.
HEALTHY = {
    "pid": 4242,
    "mode": "observe",
    "phase": "running",
    "running": True,
    "last_loop_at": "2027-01-15T07:55:00Z",
    "started_at": "2027-01-15T07:00:00Z",
    "components": {
        "engine": {"severity": "critical", "enabled": True, "kind": "thread",
                   "started": True, "running": True, "stalled": False,
                   "last_error": ""},
        "page": {"severity": "optional", "enabled": True, "kind": "service",
                 "started": True, "running": True, "stalled": False,
                 "last_error": ""},
    },
}


def stamp(seconds_ago: float, *, sep: str = "Z") -> str:
    moment = time.gmtime(NOW - seconds_ago)
    text = time.strftime("%Y-%m-%dT%H:%M:%S", moment)
    return text + ("+00:00" if sep == "+00:00" else "Z")


def snap(**overrides) -> dict:
    """``HEALTHY`` with ``last_loop_at`` moved 5 s before ``NOW``, then overrides."""
    out = json.loads(json.dumps(HEALTHY))
    out["last_loop_at"] = stamp(5)
    out.update(overrides)
    return out


class Project(unittest.TestCase):
    def run_project(self, snapshot: dict, **kwargs) -> dict:
        kwargs.setdefault("process_state", lambda _pid: True)
        return projection.project(snapshot, now=NOW, **kwargs)

    # ------------------------------------------------------------- healthy
    def test_healthy_engine_is_alive_ready_and_clean(self) -> None:
        out = self.run_project(snap())
        self.assertIs(out["engine_alive"], True)
        self.assertIs(out["running"], True)
        self.assertIs(out["ready"], True)
        self.assertIs(out["degraded"], False)
        self.assertEqual(out["last_error"], "")
        self.assertEqual(out["phase"], "running")
        self.assertEqual(out["pid"], 4242)
        self.assertEqual(out["last_seen_at"], stamp(5))
        self.assertEqual(set(out), set(projection.OUTPUT_FIELDS))

    def test_iso_with_explicit_offset_and_epoch_seconds_are_both_fresh(self) -> None:
        for value in (stamp(5, sep="+00:00"), NOW - 5, int(NOW - 5)):
            with self.subTest(value=value):
                out = self.run_project(snap(last_loop_at=value))
                self.assertIs(out["engine_alive"], True)

    def test_components_use_the_public_whitelist(self) -> None:
        snapshot = snap()
        snapshot["components"]["engine"].update(
            {"token": "must-not-appear", "config": {"secret": "hidden"}})
        out = self.run_project(snapshot)
        self.assertEqual(out["components"]["engine"]["last_error"], "")
        self.assertNotIn("token", out["components"]["engine"])
        self.assertNotIn("config", out["components"]["engine"])
        self.assertNotIn("must-not-appear", json.dumps(out))

    # ------------------------------------------------------------- dead pid
    def test_dead_pid_is_not_alive(self) -> None:
        for pid in (0, -1, None, "4242", 4242.0, True):
            with self.subTest(pid=pid):
                out = self.run_project(snap(pid=pid))
                self.assertIs(out["engine_alive"], False)
                self.assertIs(out["ready"], False)
                self.assertIsNone(out["pid"])

    def test_process_probe_says_dead(self) -> None:
        out = self.run_project(snap(), process_state=lambda _pid: False)
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)

    def test_running_false_is_not_alive_even_with_fresh_time(self) -> None:
        out = self.run_project(snap(running=False))
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)

    # -------------------------------------------------------- 78 min stale
    def test_78_minutes_without_progress_is_stale(self) -> None:
        out = self.run_project(snap(last_loop_at=stamp(78 * 60)))
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["running"], False)
        self.assertIs(out["ready"], False)
        self.assertIs(out["degraded"], True)
        self.assertIn("no round progress", out["last_error"])
        self.assertEqual(out["last_seen_at"], stamp(78 * 60))
        self.assertEqual(out["pid"], 4242)

    def test_stale_boundary_is_inclusive(self) -> None:
        boundary = projection.DEFAULT_STALE_AFTER_S
        self.assertIs(self.run_project(snap(last_loop_at=stamp(boundary)))["engine_alive"], True)
        self.assertIs(self.run_project(snap(last_loop_at=stamp(boundary + 1)))["engine_alive"], False)

    def test_fallback_timestamps_are_used_in_declared_order(self) -> None:
        out = self.run_project(snap(last_loop_at=None, last_round_at=stamp(3)))
        self.assertIs(out["engine_alive"], True)
        self.assertEqual(out["last_seen_at"], stamp(3))
        out = self.run_project(snap(last_loop_at=None, heartbeat_at=stamp(4)))
        self.assertIs(out["engine_alive"], True)
        out = self.run_project(snap(last_loop_at=None, heartbeat_ts=NOW - 5))
        self.assertIs(out["engine_alive"], True)
        self.assertEqual(out["last_seen_at"], stamp(5))

    def test_an_unusable_timestamp_falls_through_to_the_next_field(self) -> None:
        out = self.run_project(snap(last_loop_at="not-a-time", last_round_at=stamp(2)))
        self.assertIs(out["engine_alive"], True)
        self.assertEqual(out["last_seen_at"], stamp(2))

    # --------------------------------------------------- optional conflict
    def test_optional_port_conflict_degrades_but_engine_stays_alive(self) -> None:
        conflict = "OSError: [WinError 10048] port 8765 in use"
        snapshot = snap()
        snapshot["components"]["page"].update(
            {"enabled": True, "running": False, "started": True,
             "last_error": conflict})
        out = self.run_project(snapshot)
        self.assertIs(out["engine_alive"], True)
        self.assertIs(out["ready"], False)
        self.assertIs(out["degraded"], True)
        self.assertEqual(out["last_error"], conflict)

    def test_optional_leg_switched_off_is_not_a_fault(self) -> None:
        for sentinel in ("", "disabled"):
            with self.subTest(sentinel=sentinel):
                snapshot = snap()
                snapshot["components"]["page"].update(
                    {"enabled": False, "running": False, "last_error": sentinel})
                out = self.run_project(snapshot)
                self.assertIs(out["ready"], True)
                self.assertIs(out["degraded"], False)
                self.assertEqual(out["last_error"], "")

    def test_optional_stall_is_a_fault(self) -> None:
        snapshot = snap()
        snapshot["components"]["page"].update({"stalled": True})
        out = self.run_project(snapshot)
        self.assertIs(out["degraded"], True)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_error"], "stalled")

    # -------------------------------------------------------- source fatal
    def test_source_fatal_outranks_the_optional_error(self) -> None:
        snapshot = snap()
        snapshot["components"]["page"].update(
            {"enabled": True, "last_error": "port in use"})
        snapshot["components"]["source"] = {
            "severity": "critical", "enabled": True, "kind": "thread",
            "started": True, "running": True, "stalled": False,
            "last_error": "HTTPError: 401 Unauthorized"}
        out = self.run_project(snapshot)
        self.assertIs(out["degraded"], True)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_error"], "HTTPError: 401 Unauthorized")

    def test_critical_leg_switched_off_is_a_fault(self) -> None:
        snapshot = snap()
        snapshot["components"]["source"] = {
            "severity": "critical", "enabled": False, "last_error": ""}
        out = self.run_project(snapshot)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_error"], "disabled")

    def test_missing_severity_defaults_to_critical(self) -> None:
        snapshot = snap()
        snapshot["components"]["engine"].pop("severity")
        snapshot["components"]["engine"].update({"last_error": "boom"})
        snapshot["components"]["page"].update({"enabled": True, "last_error": "page down"})
        out = self.run_project(snapshot)
        self.assertEqual(out["last_error"], "boom")

    # -------------------------------------------------------- clean stop
    def test_clean_stop_is_not_alive_and_not_degraded(self) -> None:
        out = self.run_project(snap(phase="stopped", running=False))
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)
        self.assertIs(out["degraded"], False)
        self.assertEqual(out["last_error"], "")
        self.assertEqual(out["phase"], "stopped")

    def test_stopped_services_are_not_new_faults(self) -> None:
        snapshot = snap(phase="stopped", running=False)
        snapshot["components"]["page"].update({"running": False})
        out = self.run_project(snapshot)
        self.assertIs(out["degraded"], False)
        self.assertEqual(out["last_error"], "")

    # ---------------------------------------------------------- bad time
    def test_bad_time_is_degraded_with_unknown_last_seen(self) -> None:
        for value in ("", "yesterday", "2027-13-45T99:99:99Z", True, [], float("nan")):
            with self.subTest(value=value):
                out = self.run_project(snap(last_loop_at=value))
                self.assertIs(out["engine_alive"], False)
                self.assertIs(out["degraded"], True)
                self.assertIsNone(out["last_seen_at"])

    # ------------------------------------------------------ missing fields
    def test_empty_snapshot_is_a_full_valid_answer(self) -> None:
        out = self.run_project({})
        self.assertEqual(set(out), set(projection.OUTPUT_FIELDS))
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["running"], False)
        self.assertIs(out["ready"], False)
        self.assertIs(out["degraded"], True)
        self.assertEqual(out["last_error"], "")
        self.assertEqual(out["components"], {})
        self.assertIsNone(out["phase"])
        self.assertIsNone(out["pid"])
        self.assertIsNone(out["last_seen_at"])

    def test_non_dict_snapshot_and_rows_do_not_raise(self) -> None:
        for value in (None, [], "x", 3):
            with self.subTest(value=value):
                self.assertEqual(set(self.run_project(value)),
                                 set(projection.OUTPUT_FIELDS))
        snapshot = snap()
        snapshot["components"]["broken"] = "not-a-row"
        out = self.run_project(snapshot)
        self.assertIs(out["ready"], True)

    def test_input_is_not_mutated(self) -> None:
        snapshot = snap()
        before = json.dumps(snapshot, sort_keys=True)
        self.run_project(snapshot)
        self.assertEqual(json.dumps(snapshot, sort_keys=True), before)

    # ---------------------------------------------------- published facts
    def test_a_healthy_engine_publishes_its_liveness_facts(self) -> None:
        """The three facts a page needs to word the verdict without re-judging."""
        out = self.run_project(snap())
        self.assertIs(out["process_alive"], True)
        self.assertIs(out["heartbeat_fresh"], True)
        self.assertEqual(out["last_loop_age_s"], 5.0)

    def test_a_dead_process_is_published_as_false(self) -> None:
        out = self.run_project(snap(), process_state=lambda _pid: False)
        self.assertIs(out["process_alive"], False)
        self.assertIs(out["engine_alive"], False)

    def test_a_probe_that_cannot_tell_is_none_not_dead(self) -> None:
        """``None`` is "no probe could tell"; a page may not print it as a corpse."""
        out = self.run_project(snap(), process_state=lambda _pid: None)
        self.assertIsNone(out["process_alive"])
        self.assertIs(out["engine_alive"], False)

    def test_a_stale_loop_publishes_its_age_and_a_cold_heartbeat(self) -> None:
        out = self.run_project(snap(last_loop_at=stamp(78 * 60)))
        self.assertIs(out["heartbeat_fresh"], False)
        self.assertEqual(out["last_loop_age_s"], 78 * 60.0)
        self.assertIs(out["process_alive"], True)

    def test_no_timestamp_publishes_no_age_and_no_freshness(self) -> None:
        out = self.run_project(snap(last_loop_at=None))
        self.assertIs(out["heartbeat_fresh"], False)
        self.assertIsNone(out["last_loop_age_s"])
        self.assertIs(out["process_alive"], True)

    def test_the_engine_own_degraded_flag_is_a_fault(self) -> None:
        """The runner reports its own degradation; this judge must not drop it."""
        out = self.run_project(snap(degraded=True, last_error="投递被拒：目标会话已归档"))
        self.assertIs(out["degraded"], True)
        self.assertEqual(out["last_error"], "投递被拒：目标会话已归档")

    def test_a_self_report_without_a_reason_still_degrades(self) -> None:
        out = self.run_project(snap(degraded=True, last_error=""))
        self.assertIs(out["degraded"], True)
        self.assertIn("degraded", out["last_error"])

    def test_a_clean_stop_before_the_first_round_is_not_degraded(self) -> None:
        out = self.run_project(snap(phase="stopped", running=False,
                                    last_loop_at=None))
        self.assertIs(out["degraded"], False)
        self.assertEqual(out["last_error"], "")

    def test_a_failed_stop_keeps_its_reason(self) -> None:
        out = self.run_project(snap(phase="stopped", running=False,
                                    degraded=True, last_error="source fatal"))
        self.assertIs(out["degraded"], True)
        self.assertEqual(out["last_error"], "source fatal")

    # ------------------------------------------------------ publishability
    def test_output_is_json_safe_and_carries_no_config_or_token(self) -> None:
        snapshot = snap()
        snapshot.update({"config": {"github": {"token": "ghp_secret"}},
                         "github_token": "ghp_secret", "mode": "assist"})
        out = self.run_project(snapshot)
        self.assertEqual(set(out), set(projection.OUTPUT_FIELDS))
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("ghp_secret", text)
        for key in ("config", "token", "github", "mode"):
            self.assertNotIn(key, out)


if __name__ == "__main__":
    unittest.main()
