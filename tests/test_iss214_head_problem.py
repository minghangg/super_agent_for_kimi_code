"""The doctor says *why* ``HEAD`` is unknown, not just that it is.

A ``git archive`` tree, a copied directory and a wheel install all answer
``""`` to ``rev-parse``, and so does a checkout whose HEAD is unreadable. A bare
``HEAD=unknown`` made all four read the same, which is how an end-to-end
acceptance run came to treat "no commit here" as a failed criterion (#212 → #214).

The fix is a message, not a mechanism: nothing about the engine's behaviour
changes, and a deployment without git keeps working.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from super_agent.engine_parts import probes


class HeadProblem(unittest.TestCase):
    def test_a_real_checkout_has_no_problem(self):
        self.assertEqual(probes.head_problem(), "")

    def test_a_directory_that_is_not_a_work_tree_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            why = probes.head_problem(Path(tmp))
        self.assertIn("not a git work tree", why)
        # The wording matters: it must say there is nothing to report, because
        # that is what makes "no commit" expected rather than a fault.
        self.assertIn("no commit to report", why)

    def test_the_reason_reaches_the_doctor_line(self):
        from super_agent.engine_parts import doctor

        self.assertEqual(
            doctor._why_no_head(
                lambda: "not a git work tree (/tmp/x) - no commit to report"),
            "unknown (not a git work tree (/tmp/x) - no commit to report)")

    def test_no_problem_source_keeps_the_old_wording(self):
        from super_agent.engine_parts import doctor

        self.assertEqual(doctor._why_no_head(None), "unknown")
        self.assertEqual(doctor._why_no_head(lambda: ""), "unknown")

    def test_a_broken_problem_source_does_not_break_the_line(self):
        from super_agent.engine_parts import doctor

        def boom():
            raise RuntimeError("probe died")

        # A diagnostic must never be the reason the doctor line fails.
        self.assertEqual(doctor._why_no_head(boom), "unknown")


if __name__ == "__main__":
    unittest.main()
