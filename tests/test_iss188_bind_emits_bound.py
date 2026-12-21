"""#188: ``pm_dispatch bind`` must put ``session.bound`` on the stream.

The defect #187 diagnosed is a **missing producer**, not a missing reader. The
engine rebuilds assignments from the event stream (``session_events.replay`` ->
``assignments.live_bindings`` -> ``assignments.sync``); ``issue_cli bind`` emits
``session.bound`` and ``pm_dispatch bind`` used to write only
``issue_sessions.json``. The binding looked present in the map and the engine
never saw it, so a delivery raised ``unmatched`` / ``no active worker
assignment`` while nothing failed.

That is why these tests never patch ``session_ledger.emit`` or hand-write the
stream: a fixture that writes the row itself is exactly the shape that stayed
green through #175. Every assertion below reads the bytes the real ``bind``
wrote.

Run: ``python -m pytest tests/test_iss188_bind_emits_bound.py -q``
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

from super_agent import agent_config
from super_agent import assignments as asg
from super_agent import pm_dispatch_state as state
from super_agent import session_events, session_ledger

ROOT = Path(__file__).resolve().parent.parent


def _load_tool():
    spec = importlib.util.spec_from_file_location(
        "pm_dispatch_tool_188", ROOT / "tools" / "pm_dispatch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pd = _load_tool()

SID = "session_11111111-2222-3333-4444-555555555555"
THREAD = "owner/repo#51"
KEY = "wk-188-probe-20261202"


def walk_bind(rec: dict, path: Path, *, created_here: bool, cfg: dict) -> None:
    """``record_bind`` alone, with the real writers and a root that cannot be written.

    ``cfg={}`` is the point: ``session_ledger.emit`` resolves no root and raises,
    which is the failure QA 7352241479 P1-1 reproduces. Nothing is patched past
    the walk, so the saving decision under test is the production one.
    """
    pd.walk.record_bind(rec, path, thread=THREAD, sid=SID,
                        created_here=created_here, previous="none",
                        bind=session_ledger.bind_session,
                        emit=session_ledger.emit, name=KEY, cfg=cfg)


class BindEmitsSessionBound(unittest.TestCase):
    """One real ``cmd_bind``, then the engine's own readers over the result."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # The archive check reads this machine's config and event stream. Point
        # both at paths that do not exist, so a local ``session.archived`` row
        # cannot decide a question about this scratch session. The explicit
        # state-dir variable is cleared for the same reason: a value inherited
        # from the shell would make ``cfg={}`` resolve a writable stream.
        self._env = {key: os.environ.get(key) for key in
                     ("SESS_EVENTS_STATE_DIR", "LWA_STATE_DIR",
                      "SAFKC_AGENT_CONFIG")}
        for key in ("SESS_EVENTS_STATE_DIR", "LWA_STATE_DIR"):
            os.environ.pop(key, None)
        os.environ["SAFKC_AGENT_CONFIG"] = str(self.root / "no-agent.json")
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self.tmp.cleanup()

    def cfg(self) -> dict:
        # The declared root is what ``session_ledger.emit`` resolves; nothing
        # here overrides the writer, so the row lands where the engine looks.
        return {"engine": {"session_state_dir": str(self.root)}}

    def bind(self):
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   session_key=KEY, history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--session", SID, "--activated"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value=THREAD), \
             mock.patch.object(pd, "_previous_binding", return_value="none"), \
             mock.patch.object(pd, "_cfg", side_effect=self.cfg), \
             redirect_stdout(io.StringIO()):
            rc = pd.cmd_bind(args)
        return rc, state.load(path)

    def rows(self) -> list[dict]:
        path = self.root / session_events.EVENTS_NAME
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_bind_writes_session_bound_with_the_fields_the_engine_reads(self):
        rc, rec = self.bind()
        self.assertEqual(rc, pd.EXIT_OK)
        row = self.rows()[-1]
        self.assertEqual(row["type"], session_events.BOUND)
        self.assertEqual(row["sid"], SID)
        self.assertEqual(row["role"], "worker")
        self.assertEqual(row["issue"], 51)
        self.assertEqual(row["key"], KEY)
        self.assertEqual(rec["step"], "bound")

    def test_the_binding_is_visible_to_the_engine_from_the_stream_alone(self):
        """What #187 measured as silent: bind, then look the way the engine does."""
        self.bind()
        events = session_events.load_events(self.root / session_events.EVENTS_NAME)
        replay = session_events.replay(events)
        live = asg.live_bindings(replay, THREAD, 51)
        self.assertEqual([(b["sid"], b["role"]) for b in live], [(SID, "worker")])

    def test_the_engine_creates_an_assignment_that_matches_the_worker_key(self):
        """The delivery path end to end: without the event this creates nothing."""
        self.bind()
        events = session_events.load_events(self.root / session_events.EVENTS_NAME)
        live = asg.live_bindings(session_events.replay(events), THREAD, 51)
        index: dict = {}
        out = asg.sync(index, THREAD, 51, live)
        self.assertEqual(out["created"], ["asg_51_worker_1"])
        created = index["assignments"]["asg_51_worker_1"]
        self.assertEqual(created["session_key"], KEY)
        self.assertEqual(asg.match_delivery(index, THREAD, KEY)[0], created)

    def test_a_stream_that_cannot_be_written_keeps_a_created_sid_for_the_retry(self):
        """A session this step created must be remembered or it is orphaned.

        QA 7352241479 P1-1: without the sid on disk, re-running `bind --create`
        built a second session and left the first running with nothing naming
        it. `step` still stays `checked` -- the binding is not done.
        """
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        with self.assertRaises(pd.walk.WalkRefused):
            walk_bind(rec, path, created_here=True, cfg={})
        held = state.load(path)
        self.assertEqual(held["step"], "checked", "记录不许停在 bound")
        self.assertEqual(held["session"], SID, "本工具建的会话必须记住，否则成孤儿")

    def test_a_stream_that_cannot_be_written_leaves_a_supplied_sid_alone(self):
        """An operator-supplied sid is still in their hands: save nothing."""
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        with self.assertRaises(pd.walk.WalkRefused) as ctx:
            walk_bind(rec, path, created_here=False, cfg={})
        self.assertIn(SID[:16], str(ctx.exception), "拒绝里要给出这个 sid")
        held = state.load(path)
        self.assertEqual(held["step"], "checked")
        self.assertEqual(held["session"], "", "外部给的 sid 失败时不写记录")

    def test_retrying_after_that_failure_reuses_the_same_session(self):
        """`--create` re-run must not build a second session (QA 7352241479 P1-1)."""
        made: list[str] = []
        failed = {"once": True}

        def fake_create(name, cwd, timeout=300, **_kw):
            made.append(name)
            return {"sid": SID, "last": "activated (x in 3.0s)", "name": name}

        def flaky_emit(*_a, **_kw):
            if failed["once"]:
                failed["once"] = False
                raise session_ledger.SessionLedgerError("流写不进（测试）")
            return {}

        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--create"])

        def run():
            with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
                 mock.patch.object(pd, "_thread_key", return_value=THREAD), \
                 mock.patch.object(pd, "_previous_binding", return_value="none"), \
                 mock.patch.object(pd, "_cfg", side_effect=self.cfg), \
                 mock.patch.object(pd, "_allowlist"), \
                 mock.patch.object(pd.probe, "worker_cwd", return_value=str(self.root)), \
                 mock.patch.object(pd.ops, "create_session", side_effect=fake_create), \
                 mock.patch.object(session_ledger, "emit", side_effect=flaky_emit), \
                 redirect_stdout(io.StringIO()):
                pd.cmd_bind(args)

        with self.assertRaises(pd.walk.WalkRefused):
            run()
        run()
        self.assertEqual(len(made), 1, f"只许建一个会话，实际 {made}")
        self.assertEqual(state.load(path)["session"], SID)

    # -- r3 P0-1: an archived session must never be rebound -------------------
    def test_back_after_archive_forgets_the_session(self):
        """`back` that archived a session must drop the claim on it.

        Otherwise the next `bind --create` reuses the dead sid and writes a
        `session.bound` nothing can be delivered to (QA 7352830716 P0-1).
        """
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="bound", session=SID, session_created_here=True,
                   history=["created", "checked", "bound"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["back", "--project", "demo", "--issue", "51", "--role", "worker",
             "--to", "checked"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd.ops, "archive"), redirect_stdout(io.StringIO()):
            pd.cmd_back(args)
        held = state.load(path)
        self.assertEqual(held["step"], "checked")
        self.assertEqual(held["session"], "", "归档后不许再留着这个 sid")
        self.assertFalse(held["session_created_here"])

    def test_a_dry_run_back_keeps_the_session_it_did_not_archive(self):
        """The rehearsal archives nothing, so it must forget nothing either."""
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="bound", session=SID, session_created_here=True,
                   history=["created", "checked", "bound"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["back", "--project", "demo", "--issue", "51", "--role", "worker",
             "--to", "checked", "--dry-run"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd.ops, "archive") as arch, \
             redirect_stdout(io.StringIO()):
            pd.cmd_back(args)
        arch.assert_not_called()
        held = state.load(path)
        self.assertEqual((held["step"], held["session"]), ("bound", SID))

    def test_the_reuse_branch_refuses_a_session_the_record_says_is_archived(self):
        """Second guard: a record naming an archived sid must not be rebound."""
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"}, session=SID,
                   session_created_here=True, history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--create"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value=THREAD), \
             mock.patch.object(pd, "_previous_binding", return_value="none"), \
             mock.patch.object(pd, "_cfg", side_effect=self.cfg), \
             mock.patch.object(pd, "_allowlist"), \
             mock.patch.object(pd.session_ops.console, "archived_state",
                               return_value=("yes", "服务端说 archived=true")), \
             mock.patch.object(pd.ops, "create_session") as create, \
             redirect_stdout(io.StringIO()), \
             self.assertRaises(pd.Refused) as ctx:
            pd.cmd_bind(args)
        self.assertIn(SID[:16], str(ctx.exception))
        create.assert_not_called()
        self.assertEqual(state.load(path)["step"], "checked")

    def test_a_dry_run_create_is_refused_even_when_a_session_is_on_record(self):
        """#188 r3: the rehearsal refusal must not be skipped by the reuse branch."""
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"}, session=SID,
                   session_created_here=True, history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--create", "--dry-run"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value=THREAD), \
             mock.patch.object(pd, "_previous_binding", return_value="none"), \
             mock.patch.object(pd, "_cfg", side_effect=self.cfg), \
             mock.patch.object(pd, "_allowlist"), \
             redirect_stdout(io.StringIO()), \
             self.assertRaises(pd.Refused) as ctx:
            pd.cmd_bind(args)
        self.assertIn("--dry-run", str(ctx.exception))


class BackUnbindsTheRole(unittest.TestCase):
    """#196: ``back`` is the other place a session leaves, so it unbinds too.

    ``issue_cli close`` and this step are the only two exits. A ``back`` that
    archived the session and kept the row left the thread looking live with
    nothing that could ever clear it - the measured shape was seven threads
    stuck in ``close_reconcile`` naming ``binding still registered``.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self._env = dict(os.environ)
        os.environ["SESS_EVENTS_STATE_DIR"] = str(self.state)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def bindings(self) -> dict:
        from super_agent.session_map_store import ISSUE_SESSIONS_NAME

        path = self.state / ISSUE_SESSIONS_NAME
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def run_back(self, *, dry_run: bool = False):
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="bound", session=SID, session_created_here=True,
                   history=["created", "checked", "bound"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        session_ledger.bind_session(THREAD, "worker", SID, name=KEY)
        argv = ["back", "--project", "demo", "--issue", "51", "--role", "worker",
                "--to", "checked"] + (["--dry-run"] if dry_run else [])
        args = pd.build_parser().parse_args(argv)
        table = mock.Mock()
        table.project.return_value = {"repo": "owner/repo"}
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_runtime_root", return_value=self.root), \
             mock.patch.object(pd, "_allowlist", return_value=table), \
             mock.patch.object(pd.ops, "archive"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            pd.cmd_back(args)
        return state.load(path)

    def test_an_archived_back_unbinds_this_role(self):
        self.run_back()
        self.assertEqual(self.bindings(), {},
                         "归档之后这条绑定必须一起结束")

    def test_a_dry_run_back_keeps_the_binding_it_did_not_archive(self):
        self.run_back(dry_run=True)
        self.assertIn("worker", self.bindings()[THREAD])


if __name__ == "__main__":
    unittest.main()
