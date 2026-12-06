"""L1 tests for the PM dispatch chain (#166): state machine, refusals, steps.

Four properties carry the design, and each is tested as a refusal rather than a
happy path, because the happy path is the part that already worked:

* **order is enforced** -- ``bind`` before ``checked`` and ``dispatch`` before
  ``bound`` are refused. A chain that can be entered halfway is a checklist;
* **``activated`` is a marker, not an exit code** -- a create run that exits 0
  without printing ``[dispatch] activated (`` must not bind;
* **walking back is graded** -- a session this tool created is archived, one it
  reused is not, and nothing is ever deleted;
* **the three hard-constraint greps stay empty** -- no absolute directory, no
  project name, no threshold literal in the tool (hard constraints 1/2/3).

The tool is driven through its own parser with the external commands patched:
nothing here creates a session, sends a comment or reaches GitHub.

Run: ``python -m pytest tests/test_pm_dispatch.py -q``
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from super_agent import pm_dispatch_ops as ops
from super_agent import issue_cli
from super_agent import pm_dispatch_probe as probe
from super_agent import pm_dispatch_state as state

ROOT = Path(__file__).resolve().parent.parent


def _load_tool():
    spec = importlib.util.spec_from_file_location(
        "pm_dispatch_tool", ROOT / "tools" / "pm_dispatch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pd = _load_tool()


class StateMachine(unittest.TestCase):
    """Forward one step at a time; back is graded and never deletes."""

    def record(self, **extra):
        rec = state.new_record("demo", 7, "worker")
        rec.update(extra)
        return rec

    def test_forward_must_be_one_step(self):
        rec = self.record()
        with self.assertRaises(state.StateError):
            state.advance(rec, "bound")
        self.assertEqual(state.advance(rec, "checked")["step"], "checked")

    def test_back_to_checked_after_bind_costs_an_archive_for_a_created_session(self):
        rec = self.record(step="bound", session="session_" + "a" * 32,
                          session_created_here=True)
        plan = state.back_plan(rec, "checked")
        self.assertTrue(plan["archive"])
        self.assertIn("restore", plan["reason"])

    def test_back_from_bound_leaves_a_reused_session_alone(self):
        rec = self.record(step="bound", session="session_" + "b" * 32,
                          session_created_here=False)
        plan = state.back_plan(rec, "created")
        self.assertFalse(plan["archive"])

    def test_back_from_dispatched_says_the_frame_cannot_be_recalled(self):
        rec = self.record(step="dispatched", session="session_" + "c" * 32,
                          session_created_here=True)
        plan = state.back_plan(rec, "bound")
        self.assertIn("收不回", plan["reason"])

    def test_back_from_dispatched_never_archives_a_reused_session(self):
        """QA 7309923077 P0-1: being further along does not make it ours.

        The dispatched branch used to bypass ``session_created_here``, so a
        ``back`` from ``dispatched`` archived a worker somebody else was running.
        """
        rec = self.record(step="dispatched", session="session_" + "d" * 32,
                          session_created_here=False)
        plan = state.back_plan(rec, "checked")
        self.assertFalse(plan["archive"])
        self.assertNotIn("本工具建的", plan["reason"])
        self.assertIn("收不回", plan["reason"])

    def test_back_from_dispatched_archives_what_this_tool_created(self):
        rec = self.record(step="dispatched", session="session_" + "e" * 32,
                          session_created_here=True)
        self.assertTrue(state.back_plan(rec, "checked")["archive"])

    def test_back_from_bound_archives_only_a_created_session(self):
        for created, expected in ((True, True), (False, False)):
            rec = self.record(step="bound", session="session_" + "f" * 32,
                              session_created_here=created)
            self.assertEqual(state.back_plan(rec, "created")["archive"], expected,
                             f"created_here={created}")

    def test_done_cannot_be_walked_back_by_this_tool(self):
        with self.assertRaises(state.StateError):
            state.back_plan(self.record(step="done"), "dispatched")

    def test_an_absent_record_is_an_error_not_an_empty_record(self):
        with tempfile.TemporaryDirectory() as tmp, \
             self.assertRaises(state.StateError):
            state.load(Path(tmp) / "absent.json")


class RecordRoundTrip(unittest.TestCase):
    def test_save_then_load_keeps_the_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rec.json"
            rec = state.new_record("demo", 3, "qa")
            state.advance(rec, "checked")
            state.save(path, rec)
            self.assertEqual(state.load(path)["step"], "checked")

    def test_a_corrupt_record_is_refused_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rec.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(state.StateError) as ctx:
                state.load(path)
            self.assertIn("合法 JSON", str(ctx.exception))


class StepOrdering(unittest.TestCase):
    """``bind`` and ``dispatch`` refuse to run out of order."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rec = state.new_record("demo", 11, "worker")
        self.path = state.state_path(self.root, "demo", 11, "worker")
        state.save(self.path, self.rec)
        self.args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "11", "--role", "worker",
             "--session", "session_" + "d" * 32, "--activated"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_bind_before_check_is_refused(self):
        """The refusal is a StateError; ``main`` is what turns it into rc=4."""
        with mock.patch.object(pd, "_load_record", return_value=(self.rec, self.path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             self.assertRaises(state.StateError) as ctx:
            pd.cmd_bind(self.args)
        self.assertIn("checked", str(ctx.exception))

    def test_main_maps_a_state_error_to_its_own_exit_code(self):
        argv = ["bind", "--project", "demo", "--issue", "11", "--role", "worker",
                "--session", "session_" + "d" * 32, "--activated"]
        err = io.StringIO()
        with mock.patch.object(pd, "_load_record", return_value=(self.rec, self.path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(pd.main(argv), pd.EXIT_BAD_STATE)
        self.assertIn("状态错", err.getvalue())

    def test_a_session_without_the_activated_marker_is_refused(self):
        self.rec["step"] = "checked"
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "11", "--role", "worker",
             "--session", "session_" + "d" * 32])
        with mock.patch.object(pd, "_load_record", return_value=(self.rec, self.path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             self.assertRaises(pd.Refused) as ctx:
            pd._obtain_session(self.rec, args)
        self.assertIn("--activated", str(ctx.exception))


class CreatedSessionNeedsTheMarker(unittest.TestCase):
    """Exit 0 is not proof; ``[dispatch] activated (`` is."""

    def setUp(self):
        self.rec = state.new_record("demo", 12, "worker")
        self.args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "12", "--role", "worker",
             "--create", "--cwd", "."])

    def _run(self, stdout, stderr="", rc=0):
        done = mock.Mock(returncode=rc, stdout=stdout, stderr=stderr)
        with mock.patch.object(ops.subprocess, "run", return_value=done):
            return ops.create_session("wk-demo", ".", timeout=60)

    def test_a_create_that_exited_zero_without_the_marker_is_refused(self):
        with self.assertRaises(ops.OpFailed) as ctx:
            self._run("created session_x\n")
        self.assertIn("activated", str(ctx.exception))

    def test_the_marker_plus_a_sid_is_accepted(self):
        sid = "session_" + "e" * 32
        got = self._run(f"[dispatch] activated (warm-up turn completed in 5.0s)\n"
                        f"[dispatch] session {sid}\n")
        self.assertEqual(got["sid"], sid)

    def test_the_marker_without_a_sid_is_refused(self):
        with self.assertRaises(ops.OpFailed) as ctx:
            self._run("[dispatch] activated (warm-up turn completed in 5.0s)\n")
        self.assertIn("sid", str(ctx.exception))


class HardConstraintGreps(unittest.TestCase):
    """Constraints 1-3 are measurable, so they are measured."""

    def setUp(self):
        self.source = (ROOT / "tools" / "pm_dispatch.py").read_text(encoding="utf-8")

    def test_no_absolute_directory_and_no_temp_workbench(self):
        for needle in ("C:/", "/tmp/", "new_workbench"):
            self.assertNotIn(needle, self.source, needle)

    def test_no_project_name_in_the_code(self):
        lowered = self.source.lower()
        for needle in ("superagent", "lwa"):
            self.assertNotIn(needle, lowered, needle)

    def test_no_threshold_literal(self):
        for needle in ("0.35", "0.60", "0.75", "0.90"):
            self.assertNotIn(needle, self.source, needle)

    def test_temp_files_come_from_tempfile(self):
        """The shell has no temp path; the module that writes one does."""
        ops_source = (ROOT / "super_agent" / "pm_dispatch_ops.py").read_text(encoding="utf-8")
        self.assertIn("tempfile.gettempdir()", ops_source)
        for needle in ("/tmp/", "C:/"):
            self.assertNotIn(needle, ops_source, needle)


class SessionRootKey(unittest.TestCase):
    """``agent.session_root`` refuses rather than guessing a runner-up."""

    def test_the_four_candidates_are_never_used(self):
        from super_agent import session_root
        with mock.patch("super_agent.agent_config.get", return_value=""), \
             self.assertRaises(session_root.SessionRootMissing) as ctx:
            session_root.session_root()
        message = str(ctx.exception)
        self.assertIn("agent.session_root", message)
        self.assertIn("不猜", message)

    def test_the_keyword_resolves_to_the_declared_value(self):
        from super_agent import session_root
        with mock.patch("super_agent.agent_config.get", return_value="/declared/runners"):
            # ``expanduser`` normalises separators on Windows, so compare as Paths.
            self.assertEqual(Path(session_root.resolve("session")),
                             Path("/declared/runners"))

    def test_a_plain_path_passes_through_unchanged(self):
        from super_agent import session_root
        self.assertEqual(session_root.resolve("/some/where"), "/some/where")
        self.assertEqual(session_root.resolve(""), "")


if __name__ == "__main__":
    unittest.main()


class CheckVerdicts(unittest.TestCase):
    """Four outcomes, four different answers -- not one answer with a tone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rec = state.new_record("demo", 21, "worker")
        self.path = state.state_path(self.root, "demo", 21, "worker")
        self.args = pd.build_parser().parse_args(
            ["check", "--project", "demo", "--issue", "21", "--role", "worker"])

    def tearDown(self):
        self.tmp.cleanup()

    def _check(self, bound=None, gate=None):
        out = io.StringIO()
        answer = gate or (lambda sid: ({"verdict": "allow", "code": 0,
                                        "msg": "放行", "kind": "one-shot"}, ""))
        with mock.patch.object(pd, "_load_record", return_value=(self.rec, self.path)), \
             mock.patch.object(pd, "_thread_key", return_value="o/r#21"), \
             mock.patch.object(probe, "bound_sessions", return_value=bound or {}), \
             mock.patch.object(probe, "ask_gate", side_effect=answer), \
             redirect_stdout(out):
            pd.cmd_check(self.args)
        return out.getvalue()

    def test_nothing_bound_means_create(self):
        self.assertIn("结论：create", self._check())
        self.assertEqual(self.rec["step"], "checked")

    def test_a_passing_gate_means_reuse(self):
        text = self._check({"worker": ("session_" + "1" * 32, "wk-x")},
                           lambda sid: ({"verdict": "allow", "code": 0,
                                         "msg": "放行", "kind": "one-shot"}, ""))
        self.assertIn("结论：reuse", text)

    def test_a_refusing_gate_means_refuse(self):
        text = self._check({"worker": ("session_" + "2" * 32, "wk-x")},
                           lambda sid: ({"verdict": "refuse-35", "code": 8,
                                         "msg": "≥35%", "kind": "one-shot"}, ""))
        self.assertIn("结论：refuse", text)

    def test_a_gate_that_cannot_answer_is_blocked_not_create(self):
        """Creating a second worker would leave two on one position."""
        text = self._check({"worker": ("session_" + "3" * 32, "wk-x")},
                           lambda sid: ({}, "门禁无输出"))
        self.assertIn("结论：blocked", text)
        self.assertNotIn("结论：create", text)


class Round2Regressions(unittest.TestCase):
    """The six findings of QA 7309923077, each as a refusal rather than a prose line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, step="checked", **extra):
        """The record **as the step will read it**: saved, then reloaded.

        Handing back the in-memory copy would let a test pass on a dict the real
        step never sees -- and ``cmd_*`` reloads from disk, so the fixture has to
        be the file.
        """
        rec = state.new_record("demo", 51, "worker")
        rec["step"] = step
        rec.update(extra)
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        return state.load(path), path

    # -- P0-2: a verdict with no executor is only a comment ------------------
    def test_blocked_lands_in_the_record_not_only_in_the_printed_line(self):
        decided = probe.verdict("worker", {"worker": ("session_" + "a" * 32, "wk")},
                                {}, "门禁无输出")
        self.assertEqual(decided["verdict"], "blocked")
        self.assertEqual(decided["gate"]["verdict"], "blocked")
        self.assertIn("门禁无输出", decided["gate"]["msg"])

    def test_refuse_also_lands_in_the_record(self):
        decided = probe.verdict("worker", {"worker": ("session_" + "a" * 32, "wk")},
                                {"verdict": "refuse-35", "code": 8,
                                 "msg": "≥35%", "kind": "one-shot"})
        self.assertEqual(decided["gate"]["verdict"], "refuse-35")

    def test_bind_refuses_after_a_blocked_check(self):
        held = "session_" + "a" * 32
        rec, path = self.record(session=held,
                                gate={"verdict": "blocked", "code": None,
                                      "msg": "x", "kind": ""},
                                session_created_here=False)
        self.assertTrue(probe.binding_blocker(rec))
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--create", "--cwd", "."])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             self.assertRaises(pd.Refused) as ctx:
            pd.cmd_bind(args)
        self.assertIn("blocked", str(ctx.exception))
        self.assertEqual(rec["session"], held, "blocked 之后旧绑定不许被覆盖")
        self.assertEqual(rec["step"], "checked")

    def test_bind_refuses_after_a_refused_check(self):
        rec, _path = self.record(session="session_" + "b" * 32,
                                 gate={"verdict": "refuse-35", "code": 8,
                                       "msg": "≥35%", "kind": "one-shot"})
        self.assertIn("refuse-35", probe.binding_blocker(rec))

    def test_create_verdict_allows_either_action(self):
        rec, _ = self.record(session="", gate={"verdict": "create", "code": 0})
        for creating in (True, False, None):
            self.assertEqual(probe.binding_blocker(rec, creating=creating), "",
                             f"creating={creating}")

    # -- P0-2 (r4): what ``ctx_gate`` actually answers ------------------------
    #
    # QA 7311121399: the three tests here used to be driven by a hand-written
    # ``{"verdict": "reuse"}`` -- a shape ``ctx_gate`` can never produce, and
    # that is why 53 green tests hid an open gate for a whole round. Every case
    # now goes through a real ``cmd_check`` whose gate answer is one of
    # ``ctx_gate.verdict()``'s own words, and then through a real ``cmd_bind``.
    LIVE = "session_11111111-2222-3333-4444-555555555555"
    NEW = "session_99999999-8888-7777-6666-555555555555"

    def _checked(self, gate_word, code, msg="放行", kind="one-shot"):
        """A record that has really been through ``cmd_check`` with this answer."""
        rec, path = self.record(session=self.LIVE, session_created_here=False)
        args = pd.build_parser().parse_args(
            ["check", "--project", "demo", "--issue", "51", "--role", "worker"])
        answer = {"verdict": gate_word, "code": code, "msg": msg, "kind": kind}
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value="o/r#51"), \
             mock.patch.object(probe, "bound_sessions",
                               return_value={"worker": (self.LIVE, "wk-old")}), \
             mock.patch.object(probe, "ask_gate", return_value=(answer, "")), \
             redirect_stdout(io.StringIO()):
            pd.cmd_check(args)
        return state.load(path), path

    def _bind(self, rec, path, *extra):
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             *extra])
        made = {"sid": self.NEW, "last": "x", "name": "n"}
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd, "_thread_key", return_value="o/r#51"), \
             mock.patch.object(pd, "_previous_binding", return_value="x"), \
             mock.patch.object(ops, "create_session", return_value=made), \
             mock.patch("super_agent.session_ledger.bind_session", return_value={}), \
             mock.patch.object(pd, "_cfg", return_value={
                 "engine": {"session_state_dir": str(self.root)}}), \
             redirect_stdout(io.StringIO()):
            return pd.cmd_bind(args)

    def test_reuse_is_decided_from_the_gate_word_ctx_gate_actually_says(self):
        """``ctx_gate`` says ``allow``/``warn``, never ``reuse``.

        The label is this module's own four-word answer and is written on every
        branch; reading the gate's word instead is what left ``reuse`` with no
        executor (SR r4, cid 7311179705).
        """
        for word in ("allow", "warn", "allow-unknown"):
            with self.subTest(gate=word):
                rec, _ = self.record(session=self.LIVE, session_created_here=False)
                decided = probe.verdict(
                    "worker", {"worker": (self.LIVE, "wk")},
                    {"verdict": word, "code": 0, "msg": "x", "kind": "one-shot"})
                self.assertEqual((decided["verdict"], decided["gate"]["label"]),
                                 ("reuse", "reuse"))
                self.assertEqual(decided["gate"]["verdict"], word,
                                 "门禁原词仍保留，句子要说清是哪条线")
                rec["gate"] = decided["gate"]
                self.assertEqual(probe.binding_blocker(rec, creating=False), "")
                self.assertIn("不要新建", probe.binding_blocker(rec, creating=True))

    def test_a_real_check_then_create_is_refused_for_every_allowing_gate_word(self):
        """The round-3 gap, end to end: ``cmd_check`` → ``cmd_bind --create``."""
        for word in ("allow", "warn"):
            with self.subTest(gate=word):
                rec, path = self._checked(word, 0)
                self.assertEqual(rec["gate"]["label"], "reuse", rec["gate"])
                with self.assertRaises(pd.Refused) as ctx:
                    self._bind(rec, path, "--create", "--cwd", ".")
                self.assertIn("不要新建", str(ctx.exception))
                self.assertEqual((rec["session"], rec["step"]),
                                 (self.LIVE, "checked"), f"{word}: 旧绑定不许被覆盖")

    def test_a_real_check_then_taking_the_live_session_is_allowed(self):
        rec, path = self._checked("allow", 0)
        self.assertEqual(self._bind(rec, path, "--session", self.LIVE, "--activated"), 0)
        self.assertEqual(rec["session"], self.LIVE)
        self.assertFalse(rec["session_created_here"])

    def test_hard_cap_is_a_refusal_though_it_starts_with_no_refuse_prefix(self):
        """``hard-cap`` is rc=6 and clears no ``--force``: the word most worth stopping.

        It reaches ``refuse`` by conclusion, not by spelling -- the old
        ``startswith("refuse")`` test let it through (QA 7311121399).
        """
        rec, path = self._checked("hard-cap", 6, msg="ctx 95% 硬顶")
        self.assertEqual(rec["gate"]["label"], "refuse")
        for extra in (("--create", "--cwd", "."),
                      ("--session", self.LIVE, "--activated")):
            with self.subTest(action=extra[0]):
                with self.assertRaises(pd.Refused) as ctx:
                    self._bind(rec, path, *extra)
                self.assertIn("hard-cap", str(ctx.exception))
                self.assertEqual((rec["session"], rec["step"]),
                                 (self.LIVE, "checked"))

    def test_an_unreadable_label_fails_closed(self):
        """A conclusion nobody can place must not read as "go ahead"."""
        rec, _ = self.record(session=self.LIVE, gate={"verdict": "??", "code": 0})
        self.assertEqual(probe.gate_label(rec), "blocked")
        self.assertTrue(probe.binding_blocker(rec))

    def test_a_record_from_before_the_label_existed_is_normalised(self):
        """Round-3 records on disk carry only the gate word; they still decide."""
        cases = {"allow": "reuse", "warn": "reuse", "hard-cap": "refuse",
                 "refuse-60": "refuse", "blocked": "blocked", "create": "create"}
        for word, expected in cases.items():
            with self.subTest(word=word):
                rec, _ = self.record(session=self.LIVE,
                                     gate={"verdict": word, "code": 0})
                self.assertEqual(probe.gate_label(rec), expected)

    # -- P2-7: every sentence in the refusal must actually work --------------
    def test_the_blocked_advice_is_executable(self):
        """SR r3 (cid 7310618752): the hint used to name a move ``back`` refuses.

        The old sentence said "先 back 到 checked", and ``back --to checked`` from
        ``checked`` raises. A hint that cannot be followed is worse than no hint:
        the reader concludes the tool is broken, not the state.
        """
        rec, _ = self.record(session="session_" + "f" * 32,
                             gate={"verdict": "blocked", "code": None})
        message = probe.binding_blocker(rec, creating=True)
        self.assertIn("back --to created", message)
        # The advice, executed against the real state machine:
        self.assertTrue(state.back_plan(dict(rec), "created")["allowed"])
        # And the move it warns against really is illegal from here.
        with self.assertRaises(state.StateError):
            state.back_plan(dict(rec), "checked")

    def test_the_refuse_advice_is_executable(self):
        rec, _ = self.record(session="session_" + "g" * 32,
                             gate={"verdict": "refuse-75", "code": 5})
        message = probe.binding_blocker(rec, creating=True)
        self.assertIn("back --to created", message)
        self.assertTrue(state.back_plan(dict(rec), "created")["allowed"])

    def test_no_advice_tells_the_reader_to_back_to_checked_while_checked(self):
        for word in ("blocked", "refuse-35", "refuse-60"):
            rec, _ = self.record(session="session_" + "h" * 32,
                                 gate={"verdict": word, "code": 1})
            message = probe.binding_blocker(rec, creating=True)
            self.assertNotIn("back 到 checked", message, word)

    # -- P0-3: the same sid gate issue_cli applies ---------------------------
    def test_a_truncated_sid_is_refused_before_it_enters_the_ledger(self):
        rec, path = self.record()
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--session", "session_deadbeef", "--activated"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value="o/r#51"), \
             self.assertRaises(pd.Refused) as ctx:
            pd.cmd_bind(args)
        self.assertIn("完整 sid 形态", str(ctx.exception))
        self.assertEqual(rec.get("session") or "", "")
        self.assertEqual(rec["step"], "checked")

    def test_the_shape_rule_is_the_one_issue_cli_uses(self):
        from super_agent import session_ledger
        self.assertTrue(session_ledger.sid_problem("session_deadbeef"))
        self.assertEqual(session_ledger.sid_problem(
            "session_11111111-2222-3333-4444-555555555555"), "")

    # -- P1-4: "cannot read" is not "nothing there" --------------------------
    def test_a_corrupt_project_table_is_reported_not_swallowed(self):
        bad = self.root / "projects.json"
        bad.write_text("{not json", encoding="utf-8")
        with mock.patch.object(probe.agent_config, "projects", return_value={}), \
             mock.patch.object(probe.agent_config, "projects_file", return_value=str(bad)):
            names, problem = probe.github_only_projects(["a"])
        self.assertEqual(names, [])
        self.assertIn("读不出", problem)

    def test_an_absent_project_table_is_reported_with_its_path(self):
        """A declared-but-missing table is still named, not silently empty."""
        missing = self.root / "nope.json"
        with mock.patch.object(probe.agent_config, "projects", return_value={}),              mock.patch.object(probe.agent_config, "projects_file",
                               return_value=str(missing)),              mock.patch.dict(os.environ, {"SAFKC_PROJECTS_FILE": str(missing)}):
            names, problem = probe.github_only_projects(["a"])
        self.assertEqual(names, [])
        self.assertIn(str(missing), problem)

    def test_an_unconfigured_table_falls_back_to_the_checkout_default(self):
        """#185 r5: one reader, so it sees the same table ``issue_cli`` sees.

        The old copy stopped after ``paths.projects_file`` and therefore answered
        "no extra projects" on a deployment whose table was the checkout default
        -- the absent/broken confusion this function exists to avoid (QA
        7340159831 P2-1).
        """
        # #209 r3 class 2: the fallback target is `<checkout>/config/gh_projects
        # .json`, an untracked overlay. A clone has none, so the case read a
        # refusal and reported it as a problem -- it was asserting the laptop.
        # Patch the constant at a temporary table instead: the subject is the
        # *fallback chain*, not the file that happens to be on disk.
        with tempfile.TemporaryDirectory() as tmp:
            fallback = Path(tmp) / "gh_projects.json"
            fallback.write_text(json.dumps({"projects": {"b": "owner/b"}}),
                                encoding="utf-8")
            with mock.patch.object(probe.agent_config, "projects", return_value={}),                  mock.patch.object(probe.agent_config, "projects_file", return_value=""),                  mock.patch.object(issue_cli, "DEFAULT_PROJECTS", fallback),                  mock.patch.dict(os.environ, {"SAFKC_PROJECTS_FILE": ""}):
                names, problem = probe.github_only_projects(["a"])
        self.assertEqual(problem, "", "a readable fallback table is not a problem")
        self.assertEqual(names, ["b"], "the checkout default must be read")
        self.assertNotIn("a", names)


    # -- P1-5: a relative cwd is refused, never anchored ----------------------
    def test_a_relative_cwd_is_refused_and_names_project_field_and_value(self):
        """SR r3: no basis may be guessed -- not the cwd, not the deployment root."""
        with self.assertRaises(probe.RelativeCwd) as ctx:
            probe.absolute_cwd(".", "demo")
        message = str(ctx.exception)
        self.assertIn("'demo'", message)
        self.assertIn("'.'", message)
        self.assertIn("绝对路径", message)

    def test_a_relative_cwd_never_resolves_to_the_process_directory(self):
        for raw in (".", "./x", "sub/dir"):
            with self.assertRaises(probe.RelativeCwd):
                probe.absolute_cwd(raw, "demo")

    def test_the_display_helper_shows_the_refusal_instead_of_a_usable_path(self):
        """``start`` must not print a directory the dispatcher would refuse."""
        table = mock.Mock()
        table.project.return_value = {"repo": "o/r", "cwd": "."}
        note = probe.cwd_note(table, "demo")
        self.assertIn("不可用", note)
        self.assertIn("绝对路径", note)

    def test_the_display_helper_shows_an_absolute_cwd_verbatim(self):
        table = mock.Mock()
        table.project.return_value = {"repo": "o/r", "cwd": str(self.root)}
        self.assertEqual(Path(probe.cwd_note(table, "demo")), Path(self.root))

    def test_an_absolute_cwd_passes_through(self):
        given = str(Path(self.root) / "checkout")
        self.assertEqual(Path(probe.absolute_cwd(given)), Path(given))

    def test_an_empty_cwd_is_refused_rather_than_defaulted(self):
        with self.assertRaises(LookupError):
            probe.absolute_cwd("")

    def test_an_undeclared_root_is_irrelevant_because_no_root_is_consulted(self):
        """The old design asked the workbench for a base; the ruling removed that.

        Kept as a counter-example: a relative value must be refused even when a
        deployment root *is* available, because consulting it is the guess.
        """
        with mock.patch.object(probe.agent_config, "root",
                               return_value=(Path(self.root), "env")), \
             self.assertRaises(probe.RelativeCwd):
            probe.absolute_cwd(".", "demo")

    # -- P2-6: one sentence, one place ---------------------------------------
    def test_the_two_readers_of_a_binding_say_the_same_thing(self):
        from super_agent import issue_prefix
        threads = {"o/r#6": {"worker": {"session": "session_" + "a" * 32,
                                        "name": "wk-x"}}}
        self.assertEqual(probe.describe_previous("o/r#6", "worker", threads),
                         issue_prefix.previous_binding("o/r#6", "worker", threads))

    # -- 另记: check is re-runnable ------------------------------------------
    def test_check_can_run_twice_without_walking_back(self):
        rec, path = self.record(step="created")
        args = pd.build_parser().parse_args(
            ["check", "--project", "demo", "--issue", "51", "--role", "worker"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value="o/r#51"), \
             mock.patch.object(probe, "bound_sessions", return_value={}), \
             redirect_stdout(io.StringIO()):
            pd.cmd_check(args)
            self.assertEqual(rec["step"], "checked")
            pd.cmd_check(args)
        self.assertEqual(rec["step"], "checked")
