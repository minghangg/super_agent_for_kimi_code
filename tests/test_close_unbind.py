"""#196: the one place a closing Issue's role bindings are ended.

``issue_sessions.json`` had writers but no per-role delete, so closing an Issue
left every row behind: ``binding_cleared`` could never become true and each
round wrote another ``close_reconcile.blocked`` (measured 2026-12-03: seven
threads, ``#175`` at 606 attempts).

What this file pins, each as a counter-example rather than a happy path:

* **the PM claim survives a close** - one PM covers every issue, so its binding
  is a standing appointment, and ending it would make the next round ask "who
  owns this thread" and get "nobody";
* **a role whose archive failed stays registered** - the registration is the
  only record that a live session still holds the thread;
* **the map write is not the whole ending** - the engine rebuilds its
  participant list from the event stream, so a map-only cleanup comes back as a
  fresh assignment (#196 P1-1);
* **an empty session entry still leaves** - it cannot be archived, but it is
  still a registered role to the reconciler (#186's worker row).

Run: ``python -m pytest tests/test_close_unbind.py -q``
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from super_agent import assignments as asg
from super_agent import close_unbind, session_broker, session_events, session_ledger

THREAD = "owner/demo#175"
SID_W = "session_aaaaaaaa-1111-2222-3333-444444444444"
SID_Q = "session_bbbbbbbb-1111-2222-3333-444444444444"
SID_P = "session_cccccccc-1111-2222-3333-444444444444"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self._env = dict(os.environ)
        os.environ["SESS_EVENTS_STATE_DIR"] = str(self.state)
        self.cfg = {"engine": {"session_state_dir": str(self.state)}}

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def bind(self, **roles) -> None:
        """Register the roles **and** put their ``session.bound`` rows on the stream.

        The map alone is not a binding: ``replay`` rebuilds participants from
        the stream, so a fixture that writes only the map makes every
        "replay shows nothing" assertion pass for the wrong reason - it starts
        from an empty view (#196 r3, QA 7368913556).
        """
        for role, sid in roles.items():
            session_broker.bind_role(THREAD, role, sid, name=f"key-{role}",
                                     cfg=self.cfg)
            session_ledger.emit("session.bound", cfg=self.cfg, role=role,
                                sid=sid, issue=175, key=f"key-{role}")

    def live(self, thread: str = THREAD) -> list:
        """``sid``s the engine's own replay considers live on ``thread``."""
        events = session_events.load_events(
            self.state / session_events.EVENTS_NAME)
        return [b["sid"] for b in
                asg.live_bindings(session_events.replay(events), thread, 175)]

    def bindings(self) -> dict:
        return session_broker.read_issue_sessions(self.cfg).get(THREAD) or {}


class RolesToUnbind(Base):
    def test_the_pm_role_is_never_listed(self):
        self.bind(worker=SID_W, qa=SID_Q, pm=SID_P)
        self.assertEqual(close_unbind.roles_to_unbind(self.bindings()),
                         ["qa", "worker"])

    def test_an_absent_thread_lists_nothing(self):
        self.assertEqual(close_unbind.roles_to_unbind(None), [])
        self.assertEqual(close_unbind.roles_to_unbind({}), [])


class ArchiveAndClose(Base):
    """The close path: archive first, then end only what succeeded."""

    def run_close(self, found, *, archived=True, fixed=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            result = close_unbind.archive_and_close(
                found, fixed=fixed or {}, archive=lambda _sid: archived,
                cfg=self.cfg)
        return result, out.getvalue()

    def test_a_successful_archive_ends_the_binding(self):
        self.bind(worker=SID_W, qa=SID_Q)
        found = [(THREAD, self.bindings())]
        result, _text = self.run_close(found)
        self.assertEqual(result["failed"], [])
        self.assertEqual(self.bindings(), {},
                         "归档成功的角色随单结束，末个角色删完整条移除")

    def test_the_pm_binding_survives(self):
        self.bind(worker=SID_W, pm=SID_P)
        found = [(THREAD, self.bindings())]
        self.run_close(found)
        self.assertEqual(sorted(self.bindings()), ["pm"])

    def test_a_failed_archive_keeps_the_registration(self):
        self.bind(worker=SID_W)
        found = [(THREAD, self.bindings())]
        result, text = self.run_close(found, archived=False)
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("worker", self.bindings(),
                      "归档失败时登记是「还有一个活会话」的唯一记录")
        self.assertIn("归档失败", text)

    def test_a_long_lived_session_is_neither_archived_nor_unbound(self):
        self.bind(worker=SID_W, qa=SID_Q)
        found = [(THREAD, self.bindings())]
        self.run_close(found, fixed={SID_Q: "pm-demo-1a2b3c4d"})
        self.assertEqual(sorted(self.bindings()), ["qa"],
                         "在册固定会话的登记必须留着")

    def test_an_entry_without_a_session_still_leaves(self):
        """#186's worker row: no session to archive, still a registered role."""
        self.bind(worker=SID_W)
        entry = dict(self.bindings())
        entry["at"] = {"session": "", "name": ""}
        found = [(THREAD, entry)]
        self.run_close(found)
        self.assertNotIn("at", self.bindings())

    def test_no_archive_command_keeps_every_registration(self):
        self.bind(worker=SID_W)
        found = [(THREAD, self.bindings())]
        result, text = self.run_close(found, archived=None)
        self.assertEqual(result["skipped"], 1)
        self.assertIn("worker", self.bindings())
        self.assertIn("归档命令未配置", text)

    def test_the_event_is_written_for_each_ended_role(self):
        """#196 P1-1: the map alone is not the ending.

        The assertion is on the **replay view**, not on "emit was called": a
        row without ``sid`` is dropped by ``replay``, so counting rows proved
        nothing and let a broken fix look covered (#196 r3).
        """
        self.bind(worker=SID_W, qa=SID_Q)
        self.assertEqual(sorted(self.live()), sorted([SID_W, SID_Q]),
                         "夹具必须先有活绑定，否则「解绑后为空」是同义反复")
        found = [(THREAD, self.bindings())]
        self.run_close(found)
        rows = [json.loads(line) for line in
                (self.state / session_events.EVENTS_NAME)
                .read_text(encoding="utf-8").splitlines() if line.strip()]
        unbound = [r for r in rows if r["type"] == session_events.UNBOUND]
        self.assertEqual(sorted(r["role"] for r in unbound), ["qa", "worker"])
        self.assertTrue(all(r.get("sid") for r in unbound),
                        "每行必须带 sid，否则 replay 静默丢弃")
        self.assertEqual(self.live(), [],
                         "重放视图也不许再把它们算成活绑定")


class UnbindOne(Base):
    def test_one_role_leaves_the_others_alone(self):
        self.bind(worker=SID_W, qa=SID_Q)
        self.assertEqual(close_unbind.unbind_one(THREAD, "worker", cfg=self.cfg),
                         ["worker"])
        self.assertEqual(sorted(self.bindings()), ["qa"])

    def test_the_pm_role_answers_empty_rather_than_raising(self):
        self.bind(pm=SID_P)
        self.assertEqual(close_unbind.unbind_one(THREAD, "pm", cfg=self.cfg), [])
        self.assertIn("pm", self.bindings())

    def test_it_writes_the_event_too(self):
        self.bind(worker=SID_W)
        close_unbind.unbind_one(THREAD, "worker", cfg=self.cfg)
        text = (self.state / session_events.EVENTS_NAME).read_text(encoding="utf-8")
        self.assertIn("session.unbound", text)


class UnbindThread(Base):
    def test_it_ends_every_retireable_role_and_answers_them(self):
        self.bind(worker=SID_W, qa=SID_Q, pm=SID_P)
        self.assertEqual(close_unbind.unbind_thread(THREAD, cfg=self.cfg),
                         ["qa", "worker"])
        self.assertEqual(sorted(self.bindings()), ["pm"])

    def test_a_second_run_is_empty_not_an_error(self):
        self.bind(worker=SID_W)
        close_unbind.unbind_thread(THREAD, cfg=self.cfg)
        self.assertEqual(close_unbind.unbind_thread(THREAD, cfg=self.cfg), [])


if __name__ == "__main__":
    unittest.main()
