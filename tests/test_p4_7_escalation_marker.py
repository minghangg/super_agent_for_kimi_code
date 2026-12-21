"""Public-function tests for configured and five-part escalation markers."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import triage

ALERT = ("[pm-demo-3f7c1a90]-[告警]-[supervisor-3a1bf73b]-[proj] "
         "#7 连续两轮 QA 不过，上升 supervisor 拍板")
HANDOFF = ("[pm-demo-3f7c1a90]-[交接要求]-[supervisor-3a1bf73b]-[proj] "
           "#7 开始交接")


class EscalationMarker(unittest.TestCase):
    def test_configured_markers_are_case_insensitive_and_ordered(self):
        self.assertEqual(triage.escalation_marker(
            "please [DECIDE] now", ["[blocked]", "[decide]"]), "[decide]")

    def test_first_line_mode_does_not_scan_an_explanation_below(self):
        body = "task book\n[blocked] is explained, not requested"
        self.assertEqual(triage.escalation_marker(body, ["[blocked]"]), "")
        self.assertEqual(triage.escalation_marker(
            body, ["[blocked]"], first_line_only=False), "[blocked]")

    def test_valid_alert_action_counts_without_a_configured_marker(self):
        self.assertEqual(triage.escalation_marker(ALERT, []), "[告警]")

    def test_handoff_action_is_not_a_person_decision(self):
        self.assertEqual(triage.escalation_marker(HANDOFF, []), "")

    def test_missing_or_empty_configured_markers_do_not_match(self):
        self.assertEqual(triage.escalation_marker("ordinary comment", ["", None]), "")


if __name__ == "__main__":
    unittest.main()
