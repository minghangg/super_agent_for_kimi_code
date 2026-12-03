"""#195: a closed Issue must stop looking like work in flight.

Three separate defects made one symptom: five closed Issues stayed in
``working`` on the project page for a day.

1. **Two key spaces.** ``issue_cli bind``/``close`` write
   ``<project>#<n>``; the engine keys a thread ``<owner>/<repo>#<n>``. A close
   that read one spelling printed 「未登记本单会话，跳过归档」 and left the other
   spelling as a live binding.
2. **No exit for a row the gate will not move.** A QA assignment carries the
   verdict *about* work and has no ``qa_verdict`` of its own, so
   ``assignments.complete`` refuses it by design; ``engine_parts/archive``
   skips it earlier still, because it has no delivery. Nothing ever stamped
   ``archived_at``.
3. **The page counted status, not lifecycle.** An ``archived_at`` row whose
   status a gate cannot move was still summed into ``working``.

The counter-examples matter more than the happy paths, so each class pins one
case that must **stay** ended or **stay** open.

Run: ``python -m pytest tests/test_iss195_archive_lifecycle.py -q``
"""
from __future__ import annotations

import unittest

from super_agent import assignments as asg
from super_agent import issuekey
from super_agent import workbench_ui_projects as projects
from super_agent.engine_parts import closeout

THREAD = "owner/demo#175"
SHORT = "demo#175"
NOW = "2026-12-03T01:00:00+00:00"

GOOD = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "assist",
                 "creation_mode": "pm_created", "issues": [175],
                 "actions": ["bus_inject", "collect", "reconcile", "archive"],
                 "max_active_writers": 1, "roles": ["worker", "qa"]},
    },
}


def row(aid: str, *, role="qa", status="working", archived="", issue=175,
        delivery=None, verdict=None, thread=None) -> dict:
    rec = {"id": aid, "thread": thread or THREAD, "issue": issue, "role": role,
           "sid": f"session_{aid}", "session_key": f"key-{aid}",
           "status": status, "delivery_comment_id": delivery,
           "delivery_cids": [], "matched_by": "", "created_at": NOW,
           "updated_at": NOW, "archived_at": archived, "tombstone": {}}
    if verdict:
        rec["qa_verdict"] = verdict
    return rec


class KeySpellings(unittest.TestCase):
    """One thread, two names - and a reader that must find either."""

    def test_both_spellings_are_produced_for_a_short_key(self):
        keys = issuekey.thread_spellings(
            SHORT, repo="owner/demo", project="demo")
        self.assertEqual(keys[0], SHORT, "the key given stays first")
        self.assertIn(THREAD, keys)

    def test_a_qualified_key_also_offers_the_short_form(self):
        keys = issuekey.thread_spellings(
            THREAD, repo="owner/demo", project="demo")
        self.assertIn(SHORT, keys)

    def test_a_bare_number_yields_no_invented_repository(self):
        self.assertEqual(issuekey.thread_spellings("175"), ["175"])


class StampOnClose(unittest.TestCase):
    """``closeout.stamp`` stamps the lifecycle and never fakes a status."""

    def test_a_working_row_is_stamped_and_keeps_its_status(self):
        rec = row("asg_175_qa_1")
        out = closeout.stamp(rec, now=NOW)
        self.assertTrue(out["changed"])
        self.assertEqual(rec["archived_at"], NOW)
        self.assertEqual(rec["status"], "working",
                         "the status is evidence; a close-out must not rewrite it")

    def test_stamping_twice_changes_nothing(self):
        rec = row("asg_175_qa_1")
        closeout.stamp(rec, now=NOW)
        out = closeout.stamp(rec, now="2026-12-04T00:00:00+00:00")
        self.assertFalse(out["changed"])
        self.assertEqual(rec["archived_at"], NOW)

    def test_a_cancelled_row_keeps_its_own_ending(self):
        rec = row("asg_175_qa_1", status="cancelled")
        out = closeout.stamp(rec, now=NOW)
        self.assertFalse(out["changed"])
        self.assertEqual(rec["archived_at"], "")

    def test_an_archived_row_is_not_counted_as_active(self):
        rec = row("asg_175_qa_1")
        index = {"assignments": {rec["id"]: rec}}
        self.assertEqual(asg.active_assignments(index), [rec["id"]])
        closeout.stamp(rec, now=NOW)
        self.assertEqual(asg.active_assignments(index), [],
                         "a stamped row is not work, whatever its status says")


class Settle(unittest.TestCase):
    """Which rows a close-out may end, and which it must leave alone."""

    def setUp(self):
        self.log = []

    def snap(self, *, closed=True, archived=True, running=True):
        return {"conditions": {"issue_closed": closed,
                               "binding_cleared": False,
                               "sid_archived": archived,
                               "no_running_task": running},
                "detail": {}}

    def settle(self, *rows, snap=None):
        index = {"assignments": {r["id"]: r for r in rows}}
        return closeout.settle(index, THREAD, snap=snap or self.snap(),
                               now=NOW, complete=asg.complete,
                               stamp=closeout.stamp,
                               log=self.log.append), index

    def test_a_qa_row_with_no_verdict_is_stamped(self):
        out, index = self.settle(row("asg_175_qa_1"))
        self.assertEqual(out["archived"], ["asg_175_qa_1"])
        self.assertEqual(index["assignments"]["asg_175_qa_1"]["archived_at"], NOW)

    def test_a_held_row_with_a_qa_pass_is_completed_not_stamped(self):
        """QA 7364390140: leaving held rows to the two rounds was a dead end.

        ``binding_cleared`` needs a registration cleanup no engine round
        performs, so a ``close_reconcile`` row on a proved-closed Issue could
        never finish. A QA pass on record makes ``complete`` the honest ending.
        """
        out, index = self.settle(row("asg_175_worker_1", role="worker",
                                     status="close_reconcile", verdict="pass"))
        self.assertEqual(out["completed"], ["asg_175_worker_1"])
        self.assertEqual(index["assignments"]["asg_175_worker_1"]["status"],
                         "completed")

    def test_a_held_row_without_a_pass_stays_visible(self):
        """A gate refusal is not an ending: the row keeps its held status.

        ``Counterfact6`` in ``test_close_reconcile`` pins the same rule from the
        other side - a refused thread must stay in the reconciliation scan. An
        earlier version of this test asserted the opposite and was wrong.
        """
        out, index = self.settle(row("asg_175_worker_1", role="worker",
                                     status="close_reconcile"))
        self.assertEqual(out["archived"], [])
        self.assertEqual(out["skipped"], ["asg_175_worker_1"])
        rec = index["assignments"]["asg_175_worker_1"]
        self.assertEqual(rec["status"], "close_reconcile")
        self.assertEqual(rec["archived_at"], "")

    def test_a_live_session_blocks_the_stamp(self):
        out, index = self.settle(row("asg_175_qa_1"),
                                 snap=self.snap(archived=False))
        self.assertEqual(out["archived"], [])
        self.assertEqual(index["assignments"]["asg_175_qa_1"]["archived_at"], "")

    def test_a_running_task_blocks_the_stamp(self):
        out, _index = self.settle(row("asg_175_qa_1"),
                                  snap=self.snap(running=False))
        self.assertEqual(out["archived"], [])

    def test_an_open_issue_blocks_the_stamp(self):
        out, _index = self.settle(row("asg_175_qa_1"),
                                  snap=self.snap(closed=False))
        self.assertEqual(out["archived"], [])

    def test_a_registered_binding_does_not_block_the_stamp(self):
        # The four conditions say "binding still registered"; a stale entry must
        # not hold a closed thread - that loop is what this issue is about.
        out, _index = self.settle(row("asg_175_qa_1"))
        self.assertFalse(self.snap()["conditions"]["binding_cleared"])
        self.assertEqual(out["archived"], ["asg_175_qa_1"])


class Due(unittest.TestCase):
    """``due`` bounds probes, not results."""

    def index(self, *rows):
        return {"assignments": {r["id"]: r for r in rows}}

    def test_only_closed_issues_are_due(self):
        index = self.index(row("a", issue=1), row("b", issue=2))
        states = {1: "closed", 2: "open"}
        found = closeout.due(index, issue_state=lambda n: states[n], limit=10)
        self.assertEqual([issue for _thread, issue in found], [1])

    def test_an_unknown_state_is_not_closed(self):
        index = self.index(row("a", issue=1))
        found = closeout.due(index, issue_state=lambda n: "unknown", limit=10)
        self.assertEqual(found, [])

    def test_the_limit_bounds_probes_and_stops(self):
        rows = [row(f"r{n}", issue=n, thread=f"owner/demo#{n}")
                for n in range(1, 6)]
        seen = []

        def state(number):
            seen.append(number)
            return "closed"

        found = closeout.due(self.index(*rows), issue_state=state, limit=2)
        self.assertEqual(len(found), 2)
        self.assertEqual(len(seen), 2, "probing must stop once the limit is met")

    def test_one_probe_per_issue(self):
        index = self.index(row("a", issue=1), row("b", issue=1))
        seen = []
        closeout.due(index, issue_state=lambda n: seen.append(n) or "open",
                     limit=10)
        self.assertEqual(seen, [1])


class HeldOnAProvedClose(unittest.TestCase):
    """QA 7364390140: a ``close_reconcile`` row must end on a closed Issue.

    The reported reproduction is kept verbatim as a test: one thread, one held
    row with a QA pass, every other condition proved true. Before the fix the
    row stayed ``close_reconcile`` with an empty ``archived_at`` forever -
    ``settle`` refused held rows and the two-round reconciliation needed a
    registration cleanup no engine round performs.
    """

    def snap(self):
        return {"conditions": {"issue_closed": True, "binding_cleared": False,
                               "sid_archived": True, "no_running_task": True},
                "detail": {}}

    def index(self, **over):
        rec = row("asg_186_qa_1", status="close_reconcile", verdict="pass",
                  issue=186, thread="owner/demo#186")
        rec.update(over)
        return {"meta": {"run_count": 1}, "assignments": {rec["id"]: rec}}

    def closeouts(self, index, log=None):
        from super_agent.engine_parts import close_loop
        return close_loop.issue_closeouts(
            index, cfg={"engine": {"max_closed_thread_checks": 10}},
            issue_state=lambda n: "closed",
            conditions=lambda thread, idx: self.snap(),
            complete=asg.complete, stamp=closeout.stamp,
            log=log or (lambda event: None), now=lambda: NOW)

    def test_the_reported_reproduction_now_completes(self):
        index = self.index()
        self.closeouts(index)
        rec = index["assignments"]["asg_186_qa_1"]
        self.assertEqual(rec["status"], "completed")


    def test_a_stale_registration_does_not_stop_it(self):
        # ``binding_cleared`` is the condition the stamp deliberately ignores;
        # the held path must reach ``complete`` regardless of it.
        index = self.index()
        self.closeouts(index)
        self.assertEqual(index["assignments"]["asg_186_qa_1"]["status"],
                         "completed")

    def test_repeated_failures_escalate_on_the_third_round(self):
        """``fail_loud`` §2.3: three rounds of the same fault is a fault."""
        index = self.index()
        events = []

        def boom(thread, idx):
            raise RuntimeError("session table unreadable")

        from super_agent.engine_parts import close_loop
        levels = []
        for round_no in range(1, 4):
            index["meta"]["run_count"] = round_no
            kwargs = {"cfg": {"engine": {"max_closed_thread_checks": 10}},
                      "issue_state": lambda n: "closed", "conditions": boom,
                      "complete": asg.complete, "stamp": closeout.stamp,
                      "log": events.append, "now": lambda: NOW}
            close_loop.issue_closeouts(index, **kwargs)
            levels.append(index["closeout_failures"]["owner/demo#186"]["rounds"])
        self.assertEqual(levels, [1, 2, 3])
        kinds = [event["type"] for event in events]
        self.assertEqual(kinds.count("issue.closeout_failed"), 2,
                         "the first two rounds are news, not yet a fault")
        self.assertEqual(kinds.count("issue.closeout_escalated"), 1)


class PageCounts(unittest.TestCase):
    """The page reads the lifecycle, not the status alone."""

    def test_an_archived_row_is_not_open(self):
        self.assertFalse(projects._open(row("a", archived=NOW)))
        self.assertTrue(projects._open(row("a")))

    def test_a_row_with_an_unknown_status_is_not_open(self):
        self.assertFalse(projects._open(row("a", status="something_new")))


