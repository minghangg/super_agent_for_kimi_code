"""Public-context tests for the aggregate doctor report."""
from __future__ import annotations

import unittest
from pathlib import Path

from super_agent.engine_parts import doctor_report as doctor


class Store:
    events_path = Path("events.jsonl")
    outbox_stale_s = 60.0

    def stuck_outbox(self):
        return []

    def waiting_person(self):
        return []

    def load_cursor(self):
        return {"issues": {}}

    def cursor_problem(self):
        return ""

    def load_index(self):
        return {"assignments": {}}

    def load_counters(self):
        return {"external_actions": "3"}


class Bus:
    def healthz(self):
        return {"ok": True, "ready": True, "connected": True}


def context(process=None):
    return doctor.DoctorContext(
        store=Store(), cfg={"github": {"source": "none"}}, source=None,
        bus=Bus(), projects=None, mode="observe",
        process=process or (lambda: ("process", True, "running")),
        tail_events=lambda path, limit: [], malformed_sid_row="malformed")


class Report(unittest.TestCase):
    def test_all_checks_keep_their_order_and_public_shape(self):
        result = doctor.report(context())
        self.assertEqual(result["external_actions"], 3)
        self.assertEqual(result["mode"], "observe")
        self.assertEqual([row["name"] for row in result["checks"]], [
            "process", "bus", "github", "config", "outbox", "waiting-person",
            "cursor", "pm-task-book", "assignments", "supervisor-visibility",
            "charters"])
        self.assertEqual(result["checks"][2]["detail"], "source=none (skipped)")
        self.assertTrue(all("label" in row and "level" in row
                            for row in result["checks"]))

    def test_failed_process_keeps_its_specific_level_and_label(self):
        result = doctor.report(context(
            lambda: ("process", False, "dead", "fail", "process-dead")))
        self.assertEqual(result["checks"][0], {
            "name": "process", "ok": False, "detail": "dead",
            "level": "fail", "label": "process-dead"})


if __name__ == "__main__":
    unittest.main()
