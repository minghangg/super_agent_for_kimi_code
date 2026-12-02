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
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from super_agent import assignments as asg
from super_agent import pm_dispatch_state as state
from super_agent import session_events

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


class BindEmitsSessionBound(unittest.TestCase):
    """One real ``cmd_bind``, then the engine's own readers over the result."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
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

    def test_a_stream_that_cannot_be_written_refuses_instead_of_half_binding(self):
        """The maps may already be written; the step must still not look done."""
        rec = state.new_record("demo", 51, "worker")
        rec.update(step="checked", gate={"label": "create"},
                   history=["created", "checked"])
        path = state.state_path(self.root, "demo", 51, "worker")
        state.save(path, rec)
        args = pd.build_parser().parse_args(
            ["bind", "--project", "demo", "--issue", "51", "--role", "worker",
             "--session", SID, "--activated"])
        with mock.patch.object(pd, "_load_record", return_value=(rec, path)), \
             mock.patch.object(pd, "_thread_key", return_value=THREAD), \
             mock.patch.object(pd, "_previous_binding", return_value="none"), \
             mock.patch.object(pd, "_cfg", return_value={}), \
             redirect_stdout(io.StringIO()), \
             self.assertRaises(pd.Refused) as ctx:
            pd.cmd_bind(args)
        self.assertIn("session.bound", str(ctx.exception))
        held = state.load(path)
        self.assertEqual(held["step"], "checked", "记录不许停在 bound")
        self.assertEqual(held["session"], "", "会话号也不许写：绑定没完成")


if __name__ == "__main__":
    unittest.main()
