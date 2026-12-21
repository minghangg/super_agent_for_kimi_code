"""Public-input tests for health snapshot projection and bus probing."""
from __future__ import annotations

import unittest

from super_agent import health


def values(**changes):
    data = {"pid": 123, "mode": "assist", "last_loop_at": "loop",
            "last_successful_action_at": "action", "started_at": "start",
            "code_commit": "abc", "worktree_dirty": False,
            "active_assignments": 2}
    data.update(changes)
    return health.HealthInput(**data)


class Project(unittest.TestCase):
    def test_fault_reasons_are_deduplicated_and_force_degraded(self):
        record = health.project(values(
            index_error="same", stream_error="stream", bus_last_error="bus"),
            error="same", running=False, phase="stopped")
        self.assertEqual(record["last_error"], "same; stream; bus")
        self.assertTrue(record["degraded"])
        self.assertFalse(record["running"])
        self.assertEqual(record["phase"], "stopped")
        self.assertEqual(record["active_assignments"], 2)

    def test_healthy_record_keeps_process_identity(self):
        record = health.project(values())
        self.assertEqual(record["pid"], 123)
        self.assertEqual(record["code_commit"], "abc")
        self.assertFalse(record["degraded"])
        self.assertEqual(record["last_error"], "")
        self.assertNotIn("phase", record)


class BusError(unittest.TestCase):
    def test_missing_or_healthy_probe_has_no_error(self):
        self.assertEqual(health.bus_error(None), "")
        bus = type("Bus", (), {"healthz": lambda self: {"ok": True}})()
        self.assertEqual(health.bus_error(bus), "")

    def test_exception_error_and_not_ok_are_distinct(self):
        bus = type("Bus", (), {"healthz": lambda self: (_ for _ in ()).throw(
            OSError("socket"))})()
        self.assertEqual(health.bus_error(bus), "bus: OSError: socket")
        bus = type("Bus", (), {"healthz": lambda self: {
            "ok": False, "error": "daemon down"}})()
        self.assertEqual(health.bus_error(bus), "daemon down")
        bus = type("Bus", (), {"healthz": lambda self: {"ok": False}})()
        self.assertEqual(health.bus_error(bus), "bus: not ok")


if __name__ == "__main__":
    unittest.main()
