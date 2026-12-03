"""``cli closeout``: end a closed Issue's rows, under the engine's lock.

What is pinned here, and why each one is a counter-example rather than a happy
path:

* **it refuses a running engine.** ``index.json`` has one writer; a second one
  doing read-modify-write drops a round's rows, and an atomic rename does not
  save it. The refusal is the feature.
* **it stamps nothing it cannot prove.** An unarchived sid, or an unreadable
  session table, leaves the row alone and says so - an unproved thread waits for
  the engine's round instead of being closed on a guess.
* **``--dry-run`` writes nothing at all.** Not the index, not the event log.
* **a held row is left alone.** ``waiting_release``/``close_reconcile`` still
  have a completion path (four conditions, two rounds); stamping them would
  hide the real state.

Run: ``python -m pytest tests/test_iss195_closeout_cli.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import cli, cli_closeout_options
from super_agent.pidlock import PidLock
from super_agent.store import Store

THREAD = "owner/demo#175"
NOW = "2026-12-03T01:00:00+00:00"


def row(aid: str, *, role="qa", status="working", archived="", issue=175,
        sid=None, verdict=None) -> dict:
    rec = {"id": aid, "thread": THREAD, "issue": issue, "role": role,
            "sid": sid if sid is not None else f"session_{aid}",
            "status": status, "delivery_comment_id": None, "delivery_cids": [],
            "session_key": f"key-{aid}", "created_at": NOW, "updated_at": NOW,
            "archived_at": archived, "tombstone": {}}
    if verdict:
        rec["qa_verdict"] = verdict
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.store = Store(self.state)
        self.store.save_index({"version": 1, "meta": {}, "issues": {},
                               "assignments": {}})

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, *rows):
        index = self.store.load_index()
        for rec in rows:
            index["assignments"][rec["id"]] = rec
        self.store.save_index(index)

    def assignments(self) -> dict:
        return self.store.load_index()["assignments"]

    def run_cli(self, argv, *, archived=True, acquire=True, closed=True):
        out = io.StringIO()
        fake = mock.Mock()
        fake.try_acquire.return_value = (acquire, {"pid": 4242})
        fake.release.return_value = None

        class Direct:
            @staticmethod
            def session_info(sid):
                return {"archived": archived}

        with mock.patch.object(cli_closeout_options, "PidLock", return_value=fake), \
             mock.patch.object(PidLock, "try_acquire", return_value=(acquire, {"pid": 4242})), \
             mock.patch.object(cli_closeout_options, "_issue_state",
                               return_value=lambda number: "closed" if closed else "open"), \
             mock.patch.dict("sys.modules"), \
             mock.patch("super_agent.direct.session_info",
                        staticmethod(lambda sid: {"archived": archived})), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cli.main(["--state-dir", str(self.state), "closeout", *argv])
        return rc, out.getvalue()


class Lock(Base):
    def test_a_running_engine_is_refused_and_nothing_changes(self):
        self.seed(row("asg_175_qa_1"))
        rc, text = self.run_cli(["--thread", THREAD], acquire=False)
        self.assertEqual(rc, 4)
        self.assertIn("engine holds engine.pid", text)
        self.assertEqual(self.assignments()["asg_175_qa_1"]["archived_at"], "")


class Stamp(Base):
    def test_a_proved_row_is_stamped(self):
        self.seed(row("asg_175_qa_1"))
        rc, text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0, text)
        rec = self.assignments()["asg_175_qa_1"]
        self.assertTrue(rec["archived_at"])
        self.assertEqual(rec["status"], "working",
                         "the close-out records the ending, it does not rewrite history")

    def test_an_unarchived_sid_leaves_the_row_alone(self):
        self.seed(row("asg_175_qa_1"))
        rc, text = self.run_cli(["--thread", THREAD], archived=False)
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.assignments()["asg_175_qa_1"]["archived_at"], "")
        self.assertIn("nothing stamped", text)

    def test_a_held_row_with_a_qa_pass_is_completed(self):
        """QA 7364390140: ``close_reconcile`` on a proved-closed Issue must end.

        The two-round reconciliation cannot finish it - ``binding_cleared``
        needs a registration cleanup no engine round performs - so leaving held
        rows to it was a dead end. A QA pass on record means ``complete`` is the
        honest ending.
        """
        self.seed(row("asg_175_worker_1", role="worker",
                      status="close_reconcile", verdict="pass"))
        rc, text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.assignments()["asg_175_worker_1"]["status"],
                         "completed")

    def test_a_held_row_without_a_qa_pass_is_left_alone(self):
        """The gate still decides: no pass means the row is neither ended nor moved.

        Ending it would hide a refused thread from the reconciliation scan, which
        ``Counterfact6`` pins from the other side.
        """
        self.seed(row("asg_175_worker_1", role="worker",
                      status="close_reconcile"))
        rc, text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0, text)
        rec = self.assignments()["asg_175_worker_1"]
        self.assertEqual(rec["status"], "close_reconcile")
        self.assertEqual(rec["archived_at"], "")

    def test_dry_run_writes_nothing(self):
        self.seed(row("asg_175_qa_1"))
        before = (self.state / "index.json").read_bytes()
        rc, text = self.run_cli(["--thread", THREAD, "--dry-run"])
        self.assertEqual(rc, 0, text)
        self.assertIn("[dry-run]", text)
        self.assertEqual((self.state / "index.json").read_bytes(), before)

    def test_a_thread_with_no_issue_number_is_refused(self):
        rc, text = self.run_cli(["--thread", "not-a-thread"])
        self.assertEqual(rc, 2)
        self.assertIn("cannot read an issue number", text)


class Unbind(Base):
    """#196: the one-time cleanup of registrations that outlived their issue.

    ``issue_cli close`` unbinds as it closes now, but a ledger that predates
    that fix keeps every row, ``binding_cleared`` never becomes true, and each
    round writes another ``close_reconcile.blocked``. Measured 2026-12-03: seven
    threads, #175 at 606 attempts.
    """

    def seed_bindings(self, bindings: dict) -> None:
        import json
        (self.state / "issue_sessions.json").write_text(
            json.dumps(bindings, ensure_ascii=False), encoding="utf-8")

    def bindings(self) -> dict:
        import json
        path = self.state / "issue_sessions.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def test_the_session_roles_leave_and_the_pm_stays(self):
        self.seed(row("asg_175_qa_1"))
        self.seed_bindings({THREAD: {"qa": {"session": "session_q"},
                                     "worker": {"session": "session_w"},
                                     "pm": {"session": "session_p"}}})
        rc, text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0, text)
        self.assertEqual(sorted(self.bindings()[THREAD]), ["pm"],
                         "worker/qa 随单清掉，pm 跨单存活")
        self.assertIn("unbind", text)

    def test_a_dry_run_unbinds_nothing(self):
        self.seed(row("asg_175_qa_1"))
        self.seed_bindings({THREAD: {"qa": {"session": "session_q"}}})
        rc, text = self.run_cli(["--thread", THREAD, "--dry-run"])
        self.assertEqual(rc, 0, text)
        self.assertIn("qa", self.bindings()[THREAD], "演练不许改绑定")

    def test_the_unbind_is_counted_in_the_closeout_event(self):
        self.seed(row("asg_175_qa_1"))
        self.seed_bindings({THREAD: {"qa": {"session": "session_q"}}})
        rc, _text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0)
        rows = [line for line in
                (self.state / "events.jsonl").read_text("utf-8").splitlines()
                if "index.closeout" in line]
        self.assertEqual(len(rows), 1)
        self.assertIn('"unbound": 1', rows[0])

    def test_an_open_thread_named_by_thread_is_left_alone(self):
        """#196 P0-1: ``--thread`` names which thread, not that it is closed.

        Treating it as proof unbound a live Issue on the real map, and the map
        side has no undo: the worker's registration is gone and the engine stops
        seeing it. The predicate is the same one ``due`` asks.
        """
        self.seed(row("asg_175_qa_1"))
        self.seed_bindings({THREAD: {"qa": {"session": "session_q"},
                                     "worker": {"session": "session_w"}}})
        rc, text = self.run_cli(["--thread", THREAD], closed=False)
        self.assertEqual(rc, 0, text)
        self.assertIn("未关", text)
        self.assertEqual(sorted(self.bindings()[THREAD]), ["qa", "worker"],
                         "未关单的绑定必须原样保留")
        self.assertEqual(self.assignments()["asg_175_qa_1"]["archived_at"], "",
                         "未关单也不许 stamp")

    def test_the_dry_run_reports_what_it_would_unbind(self):
        """#196 P1-2: a rehearsal that changes bindings must say so."""
        self.seed(row("asg_175_qa_1"))
        self.seed_bindings({THREAD: {"qa": {"session": "session_q"},
                                     "worker": {"session": "session_w"},
                                     "pm": {"session": "session_p"}}})
        rc, text = self.run_cli(["--thread", THREAD, "--dry-run"])
        self.assertEqual(rc, 0, text)
        self.assertIn("would unbind", text)
        self.assertIn("'qa'", text)
        self.assertNotIn("'pm'", text, "演练也不许把 pm 说成会解绑")
        self.assertEqual(len(self.bindings()[THREAD]), 3, "演练不改绑定")

    def test_the_unbind_leaves_an_event_the_engine_can_replay(self):
        """#196 P1-1: the map is not the only reader.

        The engine rebuilds its participant list from the event stream every
        round, so a map-only cleanup comes back as a fresh assignment the next
        time the thread is scanned.

        The fixture writes a real ``session.bound`` first: asserting "replay
        shows nothing" against a stream that never had a binding passes whether
        or not the fix works (#196 r3).
        """
        from super_agent import assignments as asg
        from super_agent import session_events, session_ledger

        sid = "session_" + "5" * 8 + "-5555-5555-5555-" + "5" * 12
        self.seed(row("asg_175_qa_1", sid=sid))
        self.seed_bindings({THREAD: {"qa": {"session": sid}}})
        session_ledger.emit("session.bound", cfg={"engine": {
            "session_state_dir": str(self.state)}}, role="qa", sid=sid,
            issue=175, key="key-asg_175_qa_1")

        def live():
            events = session_events.load_events(self.state / "events.jsonl")
            return [b["sid"] for b in
                    asg.live_bindings(session_events.replay(events), THREAD, 175)]

        self.assertEqual(live(), [sid], "夹具必须先有活绑定")
        rc, _text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0)
        rows = [json.loads(line) for line in
                (self.state / "events.jsonl").read_text("utf-8").splitlines()
                if "session.unbound" in line]
        self.assertEqual(len(rows), 1, "每个被解绑的角色一条事件")
        self.assertEqual(rows[0]["sid"], sid, "无 sid 的行会被 replay 丢弃")
        self.assertEqual(live(), [], "重放后必须为空，否则引擎会重建 assignment")
