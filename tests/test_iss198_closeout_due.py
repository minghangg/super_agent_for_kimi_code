"""#198: ``cli closeout`` must see the threads #195 already ended.

The gap between two fixes: #195 stamped the rows of a closed thread (so
``pending_threads`` no longer lists it), #196 taught ``issue_cli close`` to
unbind (so a ledger older than it kept every registration). Neither alone
covers "ended rows, live binding": ``closeout`` answered ``nothing to do`` while
seven bindings stayed and every round wrote another ``close_reconcile.blocked``.

What is pinned here, and why each is a counter-example rather than a happy path:

* **an ended thread with a bound role is due, and only the unbind runs.** It
  must not be re-stamped: ``closed_out_at`` is the marker that keeps a
  close-out-ended row out of the held scan, and a second stamp would rewrite a
  fact that is already true.
* **an ended thread with nothing bound is not due.** The second set must stay
  empty on a clean ledger, or every closed thread costs an Issue probe forever.
* **a thread with one open row stays in the first set.** The two sets are
  disjoint; handing an unfinished thread to the unbind-only path would clear a
  registration that its owner still needs.
* **an unclosed thread is still skipped** (#196 P0-1's predicate, unchanged).
* **``--dry-run`` binds nothing.**
* **the rows' ``status`` is untouched.** A close-out records the ending; it does
  not rewrite the history of how far a thread got.

Run: ``python -m pytest tests/test_iss198_closeout_due.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import cli, cli_closeout_options, close_unbind
from super_agent.engine_parts import closeout as closeout_mod
from super_agent.pidlock import PidLock
from super_agent.store import Store

THREAD = "owner/demo#175"
OTHER = "owner/demo#176"
NOW = "2026-12-03T01:00:00+00:00"
STAMP = "2026-12-02T15:34:41+00:00"


def row(aid: str, *, thread=THREAD, issue=175, role="worker",
        status="close_reconcile", archived=STAMP, closed_out="", sid=None,
        verdict=None) -> dict:
    rec = {"id": aid, "thread": thread, "issue": issue, "role": role,
           "sid": sid if sid is not None else f"session_{aid}",
           "status": status, "delivery_comment_id": None, "delivery_cids": [],
           "session_key": f"key-{aid}", "created_at": NOW, "updated_at": NOW,
           "archived_at": archived, "closed_out_at": closed_out,
           "tombstone": {}}
    if verdict:
        rec["qa_verdict"] = verdict
    return rec


class Ended(unittest.TestCase):
    """The two helpers are pure; they decide membership before any probe."""

    def test_a_stamped_row_counts_as_ended(self):
        self.assertTrue(closeout_mod.ended(row("a")))
        self.assertTrue(closeout_mod.ended(row("b", status="completed",
                                               archived="")))

    def test_an_open_unstamped_row_does_not(self):
        self.assertFalse(closeout_mod.ended(row("c", status="close_reconcile",
                                                archived="")))

    def test_the_two_sets_are_disjoint(self):
        index = {"assignments": {
            "ended": row("ended", closed_out=STAMP),
            "open": row("open", thread=OTHER, issue=176, archived="",
                        status="close_reconcile", verdict="pass"),
        }}
        self.assertNotIn(THREAD, closeout_mod.pending_threads(index))
        self.assertIn(OTHER, closeout_mod.pending_threads(index))
        self.assertEqual(closeout_mod.ended_threads(index), {THREAD: 175})

    def test_a_thread_with_no_readable_issue_is_skipped(self):
        index = {"assignments": {"x": dict(row("x"), issue=None)}}
        self.assertEqual(closeout_mod.ended_threads(index), {})

    def test_stale_asks_the_map_before_the_issue(self):
        asked: list[int] = []
        index = {"assignments": {"e": row("e")}}
        found = closeout_mod.stale(
            index, retireable=lambda thread: False,
            issue_state=lambda n: asked.append(n) or "closed", limit=10)
        self.assertEqual(found, [])
        self.assertEqual(asked, [], "本地能答的问题不该花一次线上探测")

    def test_stale_keeps_only_proved_closed_threads(self):
        index = {"assignments": {"e": row("e")}}
        found = closeout_mod.stale(
            index, retireable=lambda thread: True,
            issue_state=lambda n: "open", limit=10)
        self.assertEqual(found, [])
        found = closeout_mod.stale(
            index, retireable=lambda thread: True,
            issue_state=lambda n: "closed", limit=10)
        self.assertEqual(found, [(THREAD, 175)])


class Bindings(unittest.TestCase):
    """#198 QA 7373606840: "no binding" and "could not read the map" differ.

    ``session_broker.read_issue_sessions`` answers ``{}`` for both, because it
    reads through ``session_map_io.read_map`` (a reader that only needs "best
    effort"). Deciding whether to unbind is not best effort: a corrupt map that
    reads as ``{}`` produced the same line a clean ledger produces.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {"engine": {"session_state_dir": str(self.root)}}

    def tearDown(self):
        self.tmp.cleanup()

    def path(self) -> Path:
        from super_agent import session_ledger
        return session_ledger.issue_sessions_path(self.cfg)

    def test_an_absent_map_is_not_a_problem(self):
        roles, problem = close_unbind.read_bindings(self.cfg)
        self.assertEqual((roles, problem), ({}, ""))

    def test_a_clean_map_reports_no_problem(self):
        self.path().write_text(json.dumps(
            {THREAD: {"qa": {"session": "q"}, "pm": {"session": "p"}}}),
            encoding="utf-8")
        roles, problem = close_unbind.read_bindings(self.cfg)
        self.assertEqual(problem, "")
        self.assertEqual(roles[THREAD], ["qa"], "pm 不随单离开")

    def test_a_corrupt_map_is_named_not_read_as_empty(self):
        self.path().write_text("{not json", encoding="utf-8")
        roles, problem = close_unbind.read_bindings(self.cfg)
        self.assertEqual(roles, {})
        self.assertIn("解析失败", problem)

    def test_a_non_object_map_is_named(self):
        self.path().write_text("[]", encoding="utf-8")
        _roles, problem = close_unbind.read_bindings(self.cfg)
        self.assertIn("顶层不是对象", problem)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.store = Store(self.state)
        self.store.save_index({"version": 1, "meta": {}, "issues": {},
                               "assignments": {}})

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, *rows, bindings=None):
        index = self.store.load_index()
        for rec in rows:
            index["assignments"][rec["id"]] = rec
        self.store.save_index(index)
        if bindings is not None:
            (self.state / "issue_sessions.json").write_text(
                json.dumps(bindings, ensure_ascii=False), encoding="utf-8")

    def bindings(self) -> dict:
        path = self.state / "issue_sessions.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def assignments(self) -> dict:
        return self.store.load_index()["assignments"]

    def run_cli(self, argv=(), *, archived=True, closed=None):
        out = io.StringIO()
        fake = mock.Mock()
        fake.try_acquire.return_value = (True, {"pid": 4242})
        fake.release.return_value = None
        state = {"closed": True} if closed is None else closed

        def probe(number):
            return "closed" if state["closed"] else "open"

        with mock.patch.object(cli_closeout_options, "PidLock", return_value=fake), \
             mock.patch.object(PidLock, "try_acquire",
                               return_value=(True, {"pid": 4242})), \
             mock.patch.object(cli_closeout_options, "_issue_state",
                               return_value=probe), \
             mock.patch("super_agent.direct.session_info",
                        staticmethod(lambda sid: {"archived": archived})), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cli.main(["--state-dir", str(self.state), "closeout", *argv])
        return rc, out.getvalue()

    def test_an_ended_thread_with_a_binding_is_unbound_and_not_restamped(self):
        """The #198 shape: rows ended by #195, registration left by a pre-#196 close."""
        self.seed(row("asg_175_worker_1"),
                  bindings={THREAD: {"qa": {"session": "session_q"},
                                     "worker": {"session": "session_w"},
                                     "pm": {"session": "session_p"}}})
        before = self.assignments()["asg_175_worker_1"]
        rc, text = self.run_cli()
        self.assertEqual(rc, 0, text)
        self.assertEqual(sorted(self.bindings()[THREAD]), ["pm"])
        self.assertIn("unbind", text)
        after = self.assignments()["asg_175_worker_1"]
        self.assertEqual(after["closed_out_at"], before["closed_out_at"],
                         "已收尾的行不再 stamp")
        self.assertEqual(after["status"], before["status"],
                         "收尾记录结束，不改写线程走到哪一步")

    def test_an_ended_thread_with_nothing_bound_is_not_due(self):
        self.seed(row("asg_175_worker_1"))
        rc, text = self.run_cli()
        self.assertEqual(rc, 0, text)
        self.assertIn("nothing to do", text)
        self.assertEqual(self.bindings(), {})

    def test_a_corrupt_map_fails_loudly_instead_of_nothing_to_do(self):
        """QA 7373606840: a corrupt map must not read as "no leftovers".

        Before the fix the corrupt file went through ``session_map_io.read_map``
        (``{}``) and the command answered ``nothing to do`` with ``rc=0`` - the
        same output a clean ledger gives, so all seven stale threads would go
        untouched and nobody could tell.
        """
        self.seed(row("asg_175_worker_1"))
        (self.state / "issue_sessions.json").write_text("{not json",
                                                        encoding="utf-8")
        rc, text = self.run_cli()
        self.assertEqual(rc, 3, text)
        self.assertIn("绑定表读不出", text)
        self.assertNotIn("nothing to do - no closed thread", text,
                         "坏 map 不许与干净账本同形")

    def test_an_absent_map_is_still_a_clean_ledger(self):
        """A fresh state dir has no map at all; that must stay quiet."""
        self.seed(row("asg_175_worker_1"))
        rc, text = self.run_cli()
        self.assertEqual(rc, 0, text)
        self.assertIn("nothing to do", text)

    def test_the_corrupt_map_is_recorded_in_the_run_event(self):
        self.seed(row("asg_175_worker_1", status="working", archived="",
                      closed_out=""))
        (self.state / "issue_sessions.json").write_text("{not json",
                                                        encoding="utf-8")
        rc, _text = self.run_cli()
        self.assertEqual(rc, 3)
        rows = [json.loads(line) for line in
                (self.state / "events.jsonl").read_text("utf-8").splitlines()
                if "index.closeout" in line]
        self.assertEqual(len(rows), 1)
        self.assertIn("解析失败", rows[0]["bindings_problem"])
        self.assertEqual(rows[0]["unbound"], 0,
                         "读不出绑定表时不许声称解绑过")

    def test_the_dry_run_names_the_unreadable_map(self):
        self.seed(row("asg_175_worker_1", status="working", archived="",
                      closed_out=""))
        (self.state / "issue_sessions.json").write_text("{not json",
                                                        encoding="utf-8")
        rc, text = self.run_cli(["--dry-run"])
        self.assertEqual(rc, 3, text)
        self.assertIn("bindings unreadable", text)

    def test_the_thread_path_clears_one_ended_thread(self):
        """The per-thread form: seven stale threads, one command each."""
        self.seed(row("asg_175_worker_1"),
                  bindings={THREAD: {"qa": {"session": "session_q"}},
                            OTHER: {"qa": {"session": "session_o"}}})
        rc, text = self.run_cli(["--thread", THREAD])
        self.assertEqual(rc, 0, text)
        self.assertEqual(sorted(self.bindings().get(THREAD, {})), [])
        self.assertEqual(sorted(self.bindings()[OTHER]), ["qa"],
                         "--thread 只处理点到的那条")

    def test_a_thread_with_one_open_row_stays_in_the_first_set(self):
        """Disjointness: an unfinished thread must not reach the unbind-only path."""
        self.seed(row("asg_175_worker_1", archived="", closed_out=""),
                  row("asg_175_qa_1", role="qa", status="working", archived=""),
                  bindings={THREAD: {"qa": {"session": "session_q"}}})
        rc, text = self.run_cli()
        self.assertEqual(rc, 0, text)
        rec = self.assignments()["asg_175_qa_1"]
        self.assertTrue(rec["archived_at"], "开放行照旧走 stamp 路径")
        self.assertTrue(rec["closed_out_at"])

    def test_an_unclosed_thread_is_still_skipped(self):
        """#196 P0-1 does not come back: the probe, not the ledger, says closed."""
        self.seed(row("asg_175_worker_1"),
                  bindings={THREAD: {"qa": {"session": "session_q"}}})
        rc, text = self.run_cli(closed={"closed": False})
        self.assertEqual(rc, 0, text)
        self.assertIn("qa", self.bindings()[THREAD], "未关单绑定原样保留")

    def test_a_dry_run_reports_the_unbind_and_writes_nothing(self):
        self.seed(row("asg_175_worker_1"),
                  bindings={THREAD: {"qa": {"session": "session_q"}}})
        before = (self.state / "index.json").read_bytes()
        rc, text = self.run_cli(["--dry-run"])
        self.assertEqual(rc, 0, text)
        self.assertIn("would unbind", text)
        self.assertEqual(self.bindings()[THREAD].keys(), {"qa"})
        self.assertEqual((self.state / "index.json").read_bytes(), before)

    def test_the_run_event_counts_the_unbind(self):
        self.seed(row("asg_175_worker_1"),
                  bindings={THREAD: {"worker": {"session": "session_w"}}})
        rc, _text = self.run_cli()
        self.assertEqual(rc, 0)
        rows = [json.loads(line) for line in
                (self.state / "events.jsonl").read_text("utf-8").splitlines()
                if "index.closeout" in line]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["unbound"], 1)
        self.assertEqual(rows[0]["archived"], 0, "这一类线程不产生 stamp")


if __name__ == "__main__":
    unittest.main()
