"""L1 tests for the dual-mode dispatch chain (#185).

The chain used to be two sequences the PM picked from memory: standard issues
went ``start -> check -> bind -> dispatch``, AT issues went ``requirements
packet -> pm_router -> dispatch_cli``. This file pins the four properties that
replace that memory:

* **one entry decides the chain** -- the issue's ``flow:*`` labels, through
  :mod:`super_agent.flow`, with the project's ``at_mode`` as the fallback;
* **a two-label conflict stops** and names the supervisor, because the engine
  stops on the same condition and its answer is the one assignments follow;
* **an unapproved packet is refused**, never approved: the requirements CLI is
  the gate and this tool only forwards its refusal;
* **both modes leave the same four-step record**, with the AT version facts
  stored so a later ``dispatch`` proves which revision it sent.

Nothing here reaches GitHub: the label read, the packet fetch and the frame
send are patched at the boundary the tool itself calls.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from iss185_support import advancing_steps

from super_agent import flow as flow_mod
from super_agent import pm_dispatch_flow as dispatch_flow
from super_agent import pm_dispatch_ops as ops
from super_agent import pm_dispatch_state as state
from super_agent import pm_dispatch_walk as walk

ROOT = Path(__file__).resolve().parent.parent


def _load_tool():
    spec = importlib.util.spec_from_file_location(
        "pm_dispatch_tool_185", ROOT / "tools" / "pm_dispatch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pd = _load_tool()

#: A full sid: ``pm_dispatch`` refuses a truncated one before it can reach any
#: session broker, so the happy path has to carry a well-formed value.
SID = "session_12345678-1234-1234-1234-123456789abc"

PACKET = {
    "requirement_id": "owner/repo#185",
    "requirement_ref": "issuecomment-900",
    "revision": 2,
    "requirement_hash": "sha256:" + "a" * 64,
    "approval_ref": "issuecomment-901",
    "assignment": "asg_185_worker_1",
    "review_policy": {"plan_qa": False, "implementation_qa": True,
                      "worker_mode": "plan_and_implement", "test_level": "L1"},
}


class FlowSelection(unittest.TestCase):
    """The label wins; ``at_mode`` is the fallback; two labels stop."""

    def test_a_standard_issue_selects_the_standard_chain(self):
        chosen, note = dispatch_flow.resolve(["flow:standard"], default_at=True)
        self.assertEqual(chosen, flow_mod.STANDARD)
        self.assertIn("标签", note)

    def test_an_at_issue_selects_the_at_chain_even_when_at_mode_is_off(self):
        chosen, _note = dispatch_flow.resolve(["flow:at"], default_at=False)
        self.assertEqual(chosen, flow_mod.AT)

    def test_two_flow_labels_stop_and_name_the_supervisor(self):
        with self.assertRaises(dispatch_flow.FlowRefused) as ctx:
            dispatch_flow.resolve(["flow:at", "flow:standard"], default_at=True)
        self.assertIn("supervisor", str(ctx.exception))

    def test_no_label_falls_back_to_the_project_at_mode(self):
        self.assertEqual(dispatch_flow.resolve([], default_at=True)[0], flow_mod.AT)
        self.assertEqual(dispatch_flow.resolve([], default_at=False)[0],
                         flow_mod.STANDARD)

    def test_decide_reads_the_project_entry_and_the_issue_labels(self):
        table = mock.Mock()
        table.data = {"projects": {"demo": {"repo": "owner/repo", "at_mode": True}}}
        table.project.return_value = {"repo": "owner/repo", "at_mode": True}
        with mock.patch.object(dispatch_flow, "labels_of", return_value=[]) as read:
            chosen, _note = dispatch_flow.decide(table, "demo", 185)
        read.assert_called_once()
        self.assertEqual(chosen, flow_mod.AT)

    def test_a_project_without_a_repo_is_refused_before_any_read(self):
        table = mock.Mock()
        table.project.return_value = {"at_mode": False}
        with mock.patch.object(dispatch_flow, "labels_of") as read:
            with self.assertRaises(dispatch_flow.FlowRefused):
                dispatch_flow.decide(table, "demo", 185)
        read.assert_not_called()


class PacketGate(unittest.TestCase):
    """An unapproved packet is refused, with the sentence that says what to do."""

    def test_the_unapproved_refusal_tells_the_pm_to_wait_for_approval(self):
        text = dispatch_flow._explain("requirement is READY but not approved")
        self.assertIn("supervisor", text)
        self.assertIn("批准", text)

    def test_an_unrelated_failure_is_not_reported_as_waiting(self):
        text = dispatch_flow._explain("requirement not found: owner/repo#1")
        self.assertNotIn("先等 supervisor", text)
        self.assertIn("requirement not found", text)

    def test_a_failed_fetch_syncs_once_then_refuses_with_the_reason(self):
        with mock.patch.object(ops, "requirement_packet",
                               side_effect=ops.OpFailed("boom")) as fetch, \
             mock.patch.object(ops, "requirement_sync") as sync:
            with self.assertRaises(dispatch_flow.FlowRefused) as ctx:
                dispatch_flow.fetch_packet("demo", 185, "asg_1", output=Path("x"))
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(sync.call_count, 1)
        self.assertIn("boom", str(ctx.exception))

    def test_the_packet_is_read_back_after_a_successful_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "packet.json"
            out.write_text('{"requirement_id": "o/r#1"}', encoding="utf-8")
            with mock.patch.object(ops, "requirement_packet") as fetch:
                self.assertEqual(
                    dispatch_flow.fetch_packet("demo", 1, "asg_1", output=out),
                    {"requirement_id": "o/r#1"})
            fetch.assert_called_once()

    def test_an_unreadable_packet_file_is_refused(self):
        with self.assertRaises(dispatch_flow.FlowRefused):
            dispatch_flow.packet(Path("does-not-exist.json"))


class StartRecordsTheChain(unittest.TestCase):
    """``start`` lands ``flow`` and the packet facts in the record."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.record = state.new_record("demo", 185, "worker")
        self.path = state.state_path(self.root, "demo", 185, "worker")
        state.save(self.path, self.record)
        self.args = pd.build_parser().parse_args(
            ["start", "--project", "demo", "--issue", "185", "--role", "worker",
             "--assignment", "asg_185_worker_1"])

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, chosen, packet_data=None):
        with mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd, "_allowlist"), \
             mock.patch.object(pd.probe, "project_names", return_value=["demo"]), \
             mock.patch.object(pd.probe, "entry_of",
                               return_value={"repo": "owner/repo", "cwd": "/x"}), \
             mock.patch.object(pd.probe, "cwd_note", return_value="/x"), \
             mock.patch.object(walk.flow, "decide", return_value=(chosen, "note")), \
             mock.patch.object(walk.flow, "fetch_packet", return_value=packet_data), \
             mock.patch.object(walk.flow, "start_route",
                               return_value={"action": "dispatch",
                                             "target_role": "worker",
                                             "stage": "implement",
                                             "session": "new",
                                             "task": "short order"}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = pd.cmd_start(self.args)
            return rc, state.load(self.path), buf.getvalue()

    def test_a_standard_issue_records_the_flow_and_no_packet(self):
        rc, rec, out = self._run(flow_mod.STANDARD)
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(rec["flow"], "standard")
        self.assertEqual(rec["packet"], {})
        self.assertIn("standard", out)

    def test_an_at_issue_records_revision_hash_and_approval(self):
        rc, rec, _out = self._run(flow_mod.AT, PACKET)
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(rec["flow"], "at")
        self.assertEqual(rec["packet"]["revision"], 2)
        self.assertEqual(rec["packet"]["requirement_hash"], PACKET["requirement_hash"])
        self.assertEqual(rec["packet"]["approval_ref"], "issuecomment-901")
        self.assertEqual(rec["step"], "created")

    def test_an_at_issue_without_an_assignment_is_refused(self):
        args = pd.build_parser().parse_args(
            ["start", "--project", "demo", "--issue", "185", "--role", "worker"])
        with mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd, "_allowlist"), \
             mock.patch.object(pd.probe, "project_names", return_value=["demo"]), \
             mock.patch.object(pd.probe, "entry_of",
                               return_value={"repo": "owner/repo", "cwd": "/x"}), \
             mock.patch.object(pd.probe, "cwd_note", return_value="/x"), \
             mock.patch.object(walk.flow, "decide", return_value=(flow_mod.AT, "note")):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with self.assertRaises(pd.Refused) as ctx:
                    pd.cmd_start(args)
        self.assertIn("--assignment", str(ctx.exception))

    def test_a_route_to_a_different_role_is_refused_rather_than_rebound(self):
        with mock.patch.object(walk.flow, "start_route",
                               return_value={"action": "dispatch",
                                             "target_role": "qa", "stage": "manual",
                                             "session": "new", "task": "qa order"}), \
             mock.patch.object(walk.flow, "write_task"):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(walk.WalkRefused) as ctx:
                    walk._route(self.args, self.record, PACKET,
                                runtime_root=self.root)
        self.assertIn("--role qa", str(ctx.exception))


class DispatchCarriesTheMarker(unittest.TestCase):
    """AT dispatch sends the version marker; standard dispatch sends none."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185，原文见 Issue 正文。", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self, flow: str) -> dict:
        rec = state.new_record("demo", 185, "worker")
        rec.update(step="bound", session="session_" + "f" * 32,
                   session_key="wk-demo-185-1", flow=flow)
        if flow == "at":
            rec["packet"] = {k: PACKET[k] for k in
                             ("requirement_id", "revision", "requirement_hash",
                              "approval_ref", "requirement_ref")}
        return rec

    def _dispatch(self, rec, argv_extra=()):
        argv = ["dispatch", "--project", "demo", "--issue", "185",
                "--role", "worker", "--body-file", str(self.body), *argv_extra]
        args = pd.build_parser().parse_args(argv)
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        sent = {}
        with mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd.ops, "send_frame",
                               side_effect=lambda sid, body, **kw: sent.setdefault(
                                   "body", body) or ""), \
             mock.patch.object(pd.ops, "send_frame_with_marker",
                               side_effect=lambda sid, body, marker, **kw:
                               sent.setdefault("body", body + "\n" + marker) or ""):
            with redirect_stdout(io.StringIO()):
                rc = pd.cmd_dispatch(args)
        return rc, rec, sent.get("body", "")

    def test_an_at_dispatch_appends_the_marker_from_the_record(self):
        _rc, rec, sent = self._dispatch(self._record("at"))
        self.assertEqual(rec["step"], "dispatched")
        self.assertIn("revision: 2", sent)
        self.assertIn(PACKET["requirement_hash"], sent)

    def test_a_standard_dispatch_sends_no_marker(self):
        _rc, rec, sent = self._dispatch(self._record("standard"))
        self.assertEqual(rec["step"], "dispatched")
        self.assertNotIn("requirement:", sent)

    def test_from_router_is_refused_for_a_standard_record(self):
        with self.assertRaises(pd.Refused) as ctx:
            self._dispatch(self._record("standard"), ("--from-router",))
        self.assertIn("AT", str(ctx.exception))

    def test_from_router_without_a_written_task_is_refused(self):
        with self.assertRaises(pd.Refused) as ctx:
            self._dispatch(self._record("at"), ("--from-router",))
        self.assertIn("不存在", str(ctx.exception))


class PostCommentAndResume(unittest.TestCase):
    """The two failures QA 7337724052 found, each pinned where it broke.

    Both were invisible to the earlier suite for the same reason: the branches
    were never exercised. ``--post-comment`` had no test at all, and the walk was
    only ever started from a brand-new record -- so "resume" was never asked.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185，原文见 Issue 正文。", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self, flow: str = "standard", step: str = "bound") -> dict:
        rec = state.new_record("demo", 185, "worker")
        rec.update(step=step, session="session_" + "f" * 32,
                   session_key="wk-demo-185-1", flow=flow,
                   history=list(state.STEPS[:state.STEPS.index(step) + 1]))
        if flow == "at":
            rec["packet"] = {k: PACKET[k] for k in
                             ("requirement_id", "revision", "requirement_hash",
                              "approval_ref", "requirement_ref")}
        return rec

    def _dispatch(self, rec, argv_extra=()):
        argv = ["dispatch", "--project", "demo", "--issue", "185",
                "--role", "worker", "--body-file", str(self.body), *argv_extra]
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        posted, sent = {}, {}

        def fake_comment(project, issue, body, key, **kw):
            posted.update(body=body, project=project)
            return ""

        def fake_frame(sid, body, **kw):
            sent["body"] = body
            return ""

        def fake_frame_marked(sid, body, marker, **kw):
            sent["body"] = body + chr(10) + marker
            return ""

        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record", return_value=(rec, path)),              mock.patch.object(pd.ops, "post_comment", side_effect=fake_comment),              mock.patch.object(pd.ops, "send_frame", side_effect=fake_frame),              mock.patch.object(pd.ops, "send_frame_with_marker",
                               side_effect=fake_frame_marked):
            with redirect_stdout(io.StringIO()):
                rc = pd.main(argv)
        return rc, rec, posted, sent.get("body", "")

    def test_post_comment_runs_without_a_type_error_and_reaches_dispatched(self):
        rc, rec, posted, sent = self._dispatch(self._record(), ("--post-comment",))
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(rec["step"], "dispatched")
        self.assertIn("#185", posted["body"])
        self.assertTrue(sent)

    def test_post_comment_carries_the_marker_on_an_at_record(self):
        _rc, _rec, posted, _sent = self._dispatch(self._record("at"),
                                                  ("--post-comment",))
        self.assertIn("revision: 2", posted["body"])
        self.assertIn(PACKET["requirement_hash"], posted["body"])

    def test_post_comment_leaves_a_standard_comment_unmarked(self):
        _rc, _rec, posted, _sent = self._dispatch(self._record(),
                                                  ("--post-comment",))
        self.assertNotIn("requirement:", posted["body"])

    def test_a_record_that_stopped_at_checked_resumes_at_bind(self):
        rec = self._record(step="checked")
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        ran = []
        steps = advancing_steps(path, ran)
        with redirect_stdout(io.StringIO()):
            walk.walk_rest(None, rec, path, steps)
        self.assertEqual(ran, ["bind", "dispatch"])

    def test_a_record_that_stopped_at_bound_resumes_at_dispatch(self):
        rec = self._record(step="bound")
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        ran = []
        steps = advancing_steps(path, ran)
        with redirect_stdout(io.StringIO()):
            walk.walk_rest(None, rec, path, steps)
        self.assertEqual(ran, ["dispatch"])

    def test_a_dispatched_record_runs_nothing(self):
        rec = self._record(step="dispatched")
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        ran = []
        steps = advancing_steps(path, ran)
        with redirect_stdout(io.StringIO()):
            walk.walk_rest(None, rec, path, steps)
        self.assertEqual(ran, [])

    def test_the_pending_map_is_the_inverse_of_the_step_preconditions(self):
        self.assertEqual(walk._pending("created"), ("check", "bind", "dispatch"))
        self.assertEqual(walk._pending("checked"), ("bind", "dispatch"))
        self.assertEqual(walk._pending("bound"), ("dispatch",))
        self.assertEqual(walk._pending("dispatched"), ())


class DryRunTouchesNothing(unittest.TestCase):
    """``--dry-run`` must not create a session (QA 7337724052 P2-3).

    ``send_frame`` already honoured the flag; ``create_session`` never saw it,
    so ``start --auto --dry-run --create`` really started a process. The honest
    answer is a refusal, because there is nothing to preview before creation.

    The rest of the class pins the rule that came after it (QA 7338443485 P0):
    a rehearsal must not write the ledger or advance the record either.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185，原文见 Issue 正文。", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_under_dry_run_is_refused_before_any_process_starts(self):
        from super_agent import pm_dispatch_session as session_ops
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "185", "--role", "worker",
             "--create", "--dry-run"])
        rec = state.new_record("demo", 185, "worker")
        calls = []
        with self.assertRaises(session_ops.SessionRefused) as ctx:
            session_ops.obtain(rec, args, allowlist=lambda: None,
                               create=lambda *a, **k: calls.append(a))
        self.assertIn("--dry-run", str(ctx.exception))
        self.assertEqual(calls, [])


    def test_a_dry_run_bind_writes_no_binding_and_keeps_the_step(self):
        """QA 7338443485 P0, SR 7338482694 ①: the rehearsal's state must not move."""
        rec = state.new_record("demo", 185, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   history=["created", "checked"])
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "185", "--role", "worker",
             "--session", SID, "--activated", "--dry-run"])
        bound = []
        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record", return_value=(rec, path)),              mock.patch.object(pd, "_thread_key", return_value="owner/repo#185"),              mock.patch.object(pd, "_previous_binding", return_value="none"),              mock.patch.object(pd.session_ledger, "bind_session",
                               side_effect=lambda *a, **k: bound.append(a)):
            with redirect_stdout(io.StringIO()):
                rc = pd.cmd_bind(args)
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(bound, [])
        self.assertEqual(state.load(path)["step"], "checked")
        self.assertEqual(state.load(path)["session"], "")

    def test_a_dry_run_dispatch_does_not_advance_the_record(self):
        """Same rule on the other side: no state write when no frame is sent."""
        rec = state.new_record("demo", 185, "worker")
        rec.update(step="bound", session=SID, session_key="wk-demo-185-1",
                   flow="standard", history=["created", "checked", "bound"])
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["dispatch", "--project", "demo", "--issue", "185", "--role", "worker",
             "--body-file", str(self.body), "--dry-run"])
        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record", return_value=(rec, path)),              mock.patch.object(pd.ops, "send_frame", return_value="[dry-run]"):
            with redirect_stdout(io.StringIO()):
                rc = pd.cmd_dispatch(args)
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(state.load(path)["step"], "bound")

    def test_the_same_command_dispatches_for_real_once_the_flag_is_removed(self):
        """The rehearsal must leave the chain runnable, which is the whole point."""
        rec = state.new_record("demo", 185, "worker")
        rec.update(step="bound", session=SID, session_key="wk-demo-185-1",
                   flow="standard", history=["created", "checked", "bound"])
        path = state.state_path(self.root, "demo", 185, "worker")
        state.save(path, rec)
        base = ["dispatch", "--project", "demo", "--issue", "185", "--role", "worker",
                "--body-file", str(self.body)]
        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record",
                               side_effect=lambda a: (state.load(path), path)),              mock.patch.object(pd.ops, "send_frame", return_value="ok"):
            with redirect_stdout(io.StringIO()):
                pd.cmd_dispatch(pd.build_parser().parse_args(base + ["--dry-run"]))
                after_dry = state.load(path)["step"]
                pd.cmd_dispatch(pd.build_parser().parse_args(base))
        self.assertEqual(after_dry, "bound")
        self.assertEqual(state.load(path)["step"], "dispatched")


class CommentPassesTheKeyThrough(unittest.TestCase):
    """``--post-comment`` hands ``issue_cli`` the key it holds, unchanged.

    SR 7343143690 chose the second fix: resolution lives in ``issue_cli._repo``
    (either table's key -> owner/repo), so ``pm_dispatch`` must **not** keep a
    second reader of the project tables. r4 did, and its copy could not see the
    checkout's default table at all -- the real ``--post-comment`` stayed refused
    while every mocked test passed.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185。", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self):
        rec = state.new_record("short-key", 185, "worker")
        rec.update(step="bound", session=SID, session_key="wk-demo-185-1",
                   flow="standard", history=["created", "checked", "bound"])
        return rec

    def test_the_allowlist_key_reaches_issue_cli_verbatim(self):
        rec = self._record()
        path = state.state_path(self.root, "short-key", 185, "worker")
        state.save(path, rec)
        seen = {}

        def fake_run(cmd, timeout):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0, stdout="commented", stderr="")

        argv = ["dispatch", "--project", "short-key", "--issue", "185",
                "--role", "worker", "--body-file", str(self.body), "--post-comment"]
        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record", return_value=(rec, path)),              mock.patch.object(pd.ops, "_run", side_effect=fake_run),              mock.patch.object(pd.ops, "send_frame", return_value="ok"):
            with redirect_stdout(io.StringIO()):
                rc = pd.main(argv)
        self.assertEqual(rc, pd.EXIT_OK)
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--project") + 1], "short-key")

    def test_a_real_issue_cli_resolves_the_allowlist_key(self):
        """No mock on the resolution layer: the two real tables, via env vars."""
        from super_agent import issue_cli
        projects = self.root / "gh_projects.json"
        projects.write_text(json.dumps({"projects": {
            "demo-github-name": "owner/demo"}}), encoding="utf-8")
        allow = self.root / "allowlist.json"
        allow.write_text(json.dumps({"schema_version": 1, "projects": {
            "short-key": {"repo": "owner/demo", "cwd": ".",
                          "issues": [185], "actions": ["collect"],
                          "roles": ["worker", "qa"]}}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"SAFKC_PROJECTS_FILE": str(projects),
                                          "SAFKC_ALLOWLIST": str(allow)}):
            table = issue_cli._load_projects(None)
            self.assertEqual(
                issue_cli._repo("short-key", table,
                                allowlist=str(allow)),
                "owner/demo")

    def test_an_unknown_key_still_names_what_was_tried(self):
        from super_agent import issue_cli
        projects = self.root / "gh_projects.json"
        projects.write_text(json.dumps({"projects": {
            "demo-github-name": "owner/demo"}}), encoding="utf-8")
        allow = self.root / "allowlist.json"
        allow.write_text(json.dumps({"schema_version": 1, "projects": {}}),
                         encoding="utf-8")
        with mock.patch.dict(os.environ, {"SAFKC_PROJECTS_FILE": str(projects),
                                          "SAFKC_ALLOWLIST": str(allow)}):
            table = issue_cli._load_projects(None)
            with self.assertRaises(issue_cli.Denied) as ctx:
                issue_cli._repo("nope", table, allowlist=str(allow))
        message = str(ctx.exception)
        self.assertIn("allowlist", message)
        self.assertIn("nope", message)
        self.assertIn("demo-github-name", message)


class DispatchForwardsTheTables(unittest.TestCase):
    """``dispatch`` must be able to name the same tables ``start`` did.

    QA 7340159831 P0-1: only ``start`` had ``--projects-file``, so the flag was
    gone by the time the comment was posted -- and a comment resolved against a
    different table than the dispatch is two answers to one question.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185。", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_dispatch_parser_accepts_both_tables_and_the_env_file(self):
        args = pd.build_parser().parse_args(
            ["dispatch", "--project", "short-key", "--issue", "185",
             "--role", "worker", "--body-file", "b.md", "--post-comment",
             "--projects-file", "P.json", "--allowlist", "A.json",
             "--env-file", "E.env"])
        self.assertEqual((args.projects_file, args.allowlist, args.env_file),
                         ("P.json", "A.json", "E.env"))

    def test_the_named_tables_reach_the_comment_command(self):
        rec = state.new_record("short-key", 185, "worker")
        rec.update(step="bound", session=SID, session_key="wk-demo-185-1",
                   flow="standard", history=["created", "checked", "bound"])
        path = state.state_path(self.root, "short-key", 185, "worker")
        state.save(path, rec)
        seen = {}

        def fake_run(cmd, timeout):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0, stdout="ok", stderr="")

        argv = ["dispatch", "--project", "short-key", "--issue", "185",
                "--role", "worker", "--body-file", str(self.body),
                "--post-comment", "--projects-file", "P.json",
                "--allowlist", "A.json", "--env-file", "E.env"]
        with mock.patch.object(pd, "_runtime_root", return_value=self.root),              mock.patch.object(pd, "_load_record", return_value=(rec, path)),              mock.patch.object(pd.ops, "_run", side_effect=fake_run),              mock.patch.object(pd.ops, "send_frame", return_value="ok"):
            with redirect_stdout(io.StringIO()):
                pd.main(argv)
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--projects-file") + 1], "P.json")
        self.assertEqual(cmd[cmd.index("--allowlist") + 1], "A.json")
        self.assertEqual(cmd[cmd.index("--env-file") + 1], "E.env")


class StateBackCompat(unittest.TestCase):
    """A record written before #185 reads as one chain short, not as broken."""

    def test_an_old_record_gains_empty_flow_and_packet(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text('{"step": "created", "project": "demo", "issue": 1,'
                            ' "role": "worker", "notes": []}', encoding="utf-8")
            rec = state.load(path)
            self.assertEqual(rec["flow"], "")
            self.assertEqual(rec["packet"], {})

    def test_a_dispatch_of_an_old_record_has_no_marker_to_send(self):
        self.assertEqual(walk.marker_for({"flow": "", "packet": {}}), "")



class AutoWalksTheWholeChain(unittest.TestCase):
    """``start --auto`` runs four steps and the record proves all four."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text("处理 #185，原文见 Issue 正文。", encoding="utf-8")
        self.args = pd.build_parser().parse_args(
            ["start", "--project", "demo", "--issue", "185", "--role", "worker",
             "--auto", "--assignment", "asg_185_worker_1",
             "--session", SID, "--activated", "--body-file", str(self.body)])

    def tearDown(self):
        self.tmp.cleanup()

    def _patches(self, chosen):
        return [
            mock.patch.object(pd, "_runtime_root", return_value=self.root),
            mock.patch.object(pd, "_allowlist"),
            mock.patch.object(pd.probe, "project_names", return_value=["demo"]),
            mock.patch.object(pd.probe, "entry_of",
                              return_value={"repo": "owner/repo", "cwd": "/x"}),
            mock.patch.object(pd.probe, "cwd_note", return_value="/x"),
            mock.patch.object(pd.probe, "bound_sessions", return_value={}),
            mock.patch.object(pd.probe, "describe_previous", return_value="none"),
            mock.patch.object(pd, "_cfg", return_value={
                "engine": {"session_state_dir": str(self.root)}}),
            mock.patch.object(pd.session_ledger, "bind_session"),
            mock.patch.object(walk.flow, "decide", return_value=(chosen, "note")),
            mock.patch.object(walk.flow, "fetch_packet", return_value=PACKET),
            mock.patch.object(walk.flow, "start_route",
                              return_value={"action": "dispatch",
                                            "target_role": "worker",
                                            "stage": "implement",
                                            "session": "new",
                                            "task": "short order"}),
            mock.patch.object(pd.ops, "send_frame", return_value=""),
            mock.patch.object(pd.ops, "send_frame_with_marker", return_value=""),
        ]

    def _start(self, chosen):
        with contextlib.ExitStack() as stack:
            for patch in self._patches(chosen):
                stack.enter_context(patch)
            with redirect_stdout(io.StringIO()):
                pd.cmd_start(self.args)
        return state.load(state.state_path(self.root, "demo", 185, "worker"))

    def test_a_standard_issue_reaches_dispatched_in_one_command(self):
        rec = self._start(flow_mod.STANDARD)
        self.assertEqual(rec["step"], "dispatched")
        self.assertEqual(rec["history"],
                         ["created", "checked", "bound", "dispatched"])

    def test_an_at_issue_reaches_dispatched_and_keeps_the_revision(self):
        rec = self._start(flow_mod.AT)
        self.assertEqual(rec["step"], "dispatched")
        self.assertEqual(rec["packet"]["revision"], PACKET["revision"])

    def test_a_refusal_mid_walk_leaves_the_record_at_the_last_step_that_passed(self):
        args = pd.build_parser().parse_args(
            ["start", "--project", "demo", "--issue", "185", "--role", "worker",
             "--auto", "--create"])
        patches = self._patches(flow_mod.STANDARD)
        patches = [p for p in patches
                   if not getattr(p.attribute, "__name__", "") == "bind_session"]
        patches = [p for p in patches
                   if p.attribute != "bind_session"]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(mock.patch.object(
                pd.session_ops, "session_cwd", return_value=str(self.root)))
            stack.enter_context(mock.patch.object(
                pd.ops, "create_session",
                side_effect=ops.OpFailed("没有看到 activated")))
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(pd.Refused) as ctx:
                    pd.cmd_start(args)
        self.assertIn("activated", str(ctx.exception))
        rec = state.load(state.state_path(self.root, "demo", 185, "worker"))
        self.assertEqual(rec["step"], "checked")



if __name__ == "__main__":
    unittest.main()
