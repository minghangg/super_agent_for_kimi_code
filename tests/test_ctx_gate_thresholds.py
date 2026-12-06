"""L1 tests for the ctx-gate thresholds becoming configuration (#173).

Three states matter, and each one fails differently:

* **unconfigured** -- a fresh clone must keep the exact numbers it shipped with,
  so this test pins all six against the literals the charter quotes;
* **partially configured** -- one key set, the rest default, and the *decision*
  must follow the configured one (not just the module attribute);
* **illegal** -- out of range, wrong type, or a pair that crosses over. Each
  must WARN and fall back, never raise, and never silently keep a number nobody
  chose (#155's rule).

The end-to-end case runs the real CLI as a subprocess against a temp
``agent.json``, which is the only way to prove the file is read at all: a test
that only calls ``resolve(<dict>)`` proves the parser, not the wiring.

Run: ``python -m pytest tests/test_ctx_gate_thresholds.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import subproc_text

from super_agent import ctx_gate, ctx_gate_thresholds

ROOT = Path(__file__).resolve().parent.parent


class ThresholdParse(unittest.TestCase):
    def test_unconfigured_section_answers_the_shipped_numbers(self):
        for doc in (None, {}, {"ctx_gate": {"ledger_file": "x"}},
                    {"ctx_gate": {"thresholds": {}}}):
            with self.subTest(doc=doc):
                values, problems = ctx_gate_thresholds.resolve(doc)
                self.assertEqual(values, ctx_gate_thresholds.DEFAULTS)
                self.assertEqual(problems, [])

    def test_the_defaults_are_the_lines_the_charter_quotes(self):
        self.assertEqual(ctx_gate_thresholds.DEFAULTS, {
            "oneshot_refuse": 0.35, "refuse": 0.60, "pm_warn": 0.40,
            "pm_refuse": 0.50, "handoff": 0.75, "force_hard": 0.90})

    def test_partial_section_overrides_only_what_it_names(self):
        doc = {"ctx_gate": {"thresholds": {"oneshot_refuse": 0.20}}}
        values, problems = ctx_gate_thresholds.resolve(doc)
        self.assertEqual(problems, [])
        self.assertEqual(values["oneshot_refuse"], 0.20)
        self.assertEqual(values["refuse"], 0.60)
        self.assertEqual(values["force_hard"], 0.90)

    def test_out_of_range_values_warn_and_fall_back_one_by_one(self):
        doc = {"ctx_gate": {"thresholds": {"refuse": 1.5,
                                          "handoff": -0.1,
                                          "pm_warn": "0.4"}}}
        values, problems = ctx_gate_thresholds.resolve(doc)
        self.assertEqual(values["refuse"], 0.60)
        self.assertEqual(values["handoff"], 0.75)
        self.assertEqual(values["pm_warn"], 0.40)
        self.assertEqual(len(problems), 3, problems)
        for name in ("refuse", "handoff", "pm_warn"):
            self.assertTrue(any(name in line for line in problems), name)
        # The untouched keys stay at their defaults without being reported.
        self.assertFalse(any("force_hard" in line for line in problems))

    def test_a_boolean_is_not_a_number(self):
        """``True`` is an ``int``; reading it as 1.0 would be a silent hard cap."""
        values, problems = ctx_gate_thresholds.resolve(
            {"ctx_gate": {"thresholds": {"force_hard": True}}})
        self.assertEqual(values["force_hard"], 0.90)
        self.assertEqual(len(problems), 1)

    def test_a_non_object_section_warns_and_keeps_every_default(self):
        values, problems = ctx_gate_thresholds.resolve(
            {"ctx_gate": {"thresholds": [0.5]}})
        self.assertEqual(values, ctx_gate_thresholds.DEFAULTS)
        self.assertEqual(len(problems), 1)
        self.assertIn("应为对象", problems[0])

    def test_a_crossed_pair_warns_and_reverts_the_whole_section(self):
        """Neither member of a crossed pair can be trusted to be the typo."""
        doc = {"ctx_gate": {"thresholds": {"refuse": 0.80, "handoff": 0.70}}}
        values, problems = ctx_gate_thresholds.resolve(doc)
        self.assertEqual(values, ctx_gate_thresholds.DEFAULTS)
        self.assertTrue(any("refuse 必须小于 handoff" in line for line in problems),
                        problems)
        self.assertTrue(any("整节回退默认值" in line for line in problems), problems)

    def test_an_unknown_key_is_named_rather_than_ignored(self):
        """A typo is not the same fact as "nobody configured this" (#173 QA P1-3)."""
        doc = {"ctx_gate": {"thresholds": {"handof": 0.70}}}
        values, problems = ctx_gate_thresholds.resolve(doc)
        self.assertEqual(values, ctx_gate_thresholds.DEFAULTS)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("handof", problems[0])
        self.assertIn("可用键", problems[0])
        self.assertIn("handoff", problems[0])

    def test_an_unknown_key_does_not_hide_the_valid_ones(self):
        doc = {"ctx_gate": {"thresholds": {"handof": 0.70,
                                          "oneshot_refuse": 0.20}}}
        values, problems = ctx_gate_thresholds.resolve(doc)
        self.assertEqual(values["oneshot_refuse"], 0.20)
        self.assertEqual(values["handoff"], 0.75)
        self.assertTrue(any("handof" in line for line in problems), problems)

    def test_an_equal_pair_is_crossed(self):
        values, _ = ctx_gate_thresholds.resolve(
            {"ctx_gate": {"thresholds": {"pm_warn": 0.50, "pm_refuse": 0.50}}})
        self.assertEqual(values, ctx_gate_thresholds.DEFAULTS)

    def test_report_prints_one_warn_line_per_problem(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            values = ctx_gate_thresholds.report(
                {"ctx_gate": {"thresholds": {"refuse": 1.5}}})
        self.assertEqual(values["refuse"], 0.60)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("[ctx-gate] WARN", lines[0])
        self.assertIn("refuse=1.5", lines[0])


class GateFrame(unittest.TestCase):
    """The decision must follow the configured line, not just the attribute."""

    def setUp(self):
        self.addCleanup(ctx_gate.reload_thresholds, {})
        self.sessions = ROOT / "tests" / "no-such-sessions.json"

    def test_a_lower_oneshot_line_refuses_earlier(self):
        usage = {"ctx_state": "live", "context_usage": 0.25}
        gate = lambda: ctx_gate.verdict(
            ctx_gate.usage_of(usage), "one-shot")[:2]
        self.assertEqual(gate(), ("allow", 0))
        ctx_gate.reload_thresholds(
            {"ctx_gate": {"thresholds": {"oneshot_refuse": 0.20}}})
        self.assertEqual(gate(), ("refuse-35", ctx_gate.EXIT_REFUSE_35))

    def test_a_higher_pm_line_moves_the_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp) / "sessions.json"
            sessions.write_text(json.dumps({"pm-demo": {"id": "s_pm"}}),
                                encoding="utf-8")
            probe = lambda: ctx_gate.verdict(
                0.45, "long-lived", sid="s_pm", sessions_path=sessions)[:2]
            self.assertEqual(probe(), ("warn", 0))
            ctx_gate.reload_thresholds(
                {"ctx_gate": {"thresholds": {"pm_warn": 0.46}}})
            self.assertEqual(probe(), ("allow", 0))

    def test_reload_keeps_the_shipped_numbers_when_nothing_is_configured(self):
        ctx_gate.reload_thresholds({"ctx_gate": {"thresholds": {
            "force_hard": 0.85, "handoff": 0.95}}})   # crossed -> all defaults
        self.assertEqual(ctx_gate.THRESHOLD_FORCE_HARD, 0.90)
        self.assertEqual(ctx_gate.THRESHOLD_HANDOFF, 0.75)
        self.assertEqual(ctx_gate.PM_TIERS, {"warn": 0.40, "refuse": 0.50})

    def test_the_self_test_survives_a_configured_frame(self):
        ctx_gate.reload_thresholds(
            {"ctx_gate": {"thresholds": {"oneshot_refuse": 0.20}}})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ctx_gate.self_test()
        self.assertEqual(rc, 0, out.getvalue())


class CliWiring(unittest.TestCase):
    """``python -m super_agent.ctx_gate`` must read the file itself (#173 判据 1)."""

    def _run(self, config: dict | None) -> subprocess.CompletedProcess:
        tmp = tempfile.TemporaryDirectory(prefix="iss173_")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = root / "agent.json"
        if config is not None:
            cfg.write_text(json.dumps(config), encoding="utf-8")
        sessions = root / "sessions.json"
        sessions.write_text(json.dumps({"wk-task": {"id": "sid-one"}}),
                            encoding="utf-8")
        script = (
            "import os, sys\n"
            "os.environ['SAFKC_AGENT_CONFIG'] = sys.argv[1]\n"
            "from super_agent import ctx_gate\n"
            "ctx_gate.configure(status_provider=lambda sid: "
            "{'ctx_state': 'live', 'context_usage': 0.25},"
            " sessions_path=sys.argv[2], ledger_path=sys.argv[3])\n"
            "raise SystemExit(ctx_gate.main(['--id', 'sid-one', '--json']))\n")
        return subprocess.run(
            [sys.executable, "-c", script, str(cfg), str(sessions),
             str(root / "ledger.jsonl")],
            check=False, cwd=str(ROOT), capture_output=True, **subproc_text.TEXT)

    def test_configured_oneshot_line_changes_the_exit_code(self):
        proc = self._run({"schema_version": 1, "ctx_gate": {
            "thresholds": {"oneshot_refuse": 0.20}}})
        self.assertEqual(proc.returncode, ctx_gate.EXIT_REFUSE_35,
                         proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip())["verdict"], "refuse-35")

    def test_no_config_keeps_the_shipped_line(self):
        proc = self._run(None)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip())["verdict"], "allow")

    def test_an_illegal_value_warns_and_still_decides(self):
        proc = self._run({"schema_version": 1, "ctx_gate": {
            "thresholds": {"oneshot_refuse": 1.5}}})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[ctx-gate] WARN", proc.stderr)
        self.assertIn("oneshot_refuse=1.5", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
