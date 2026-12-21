"""Public-context tests for the AT watchdog's engine-side reading.

What moved here: the verdict lookup (``at_ledger.verdict``), the source's flow
answer with its conflict fallback (``at_routes.read_flow``), and the assembly of
the six-refusal predicate (``at_routes.needs_answer``). The properties a move
must not change:

* a conflicting-labels flow reads as ``standard``, never as ``at`` - the AT
  watchdog must not watch an Issue nobody opened a question for;
* a source with no ``flow`` method answers ``""`` (the caller's default decides);
* a stored non-mapping verdict is ``None``, not a damaged dict read as one;
* the predicate still consults the AT ledger and the requirement, not the PM
  book.

Run: ``python -m pytest tests/test_p4_7_at_watchdog.py -q``
"""
from __future__ import annotations

import unittest

from super_agent import flow
from super_agent.engine_parts import at_ledger, at_routes

THREAD = "owner/demo#7"


class Answering:
    """A source whose ``flow`` either answers or raises."""

    def __init__(self, selected="", error=None):
        self.selected, self.error = selected, error

    def flow(self, issue):
        if self.error is not None:
            raise self.error
        return self.selected


class Silent:
    """A source with no ``flow`` attribute at all."""


class VerdictLookup(unittest.TestCase):
    def test_a_stored_verdict_is_returned(self):
        index = {"at_verdicts": {THREAD: {"state": "questions"}}}
        self.assertEqual(at_ledger.verdict(index, THREAD),
                         {"state": "questions"})

    def test_an_absent_thread_is_none(self):
        self.assertIsNone(at_ledger.verdict({"at_verdicts": {}}, THREAD))
        self.assertIsNone(at_ledger.verdict({}, THREAD))

    def test_a_non_mapping_record_is_none(self):
        index = {"at_verdicts": {THREAD: "ready"}}
        self.assertIsNone(at_ledger.verdict(index, THREAD))


class FlowReading(unittest.TestCase):
    def test_the_source_answer_is_used_verbatim(self):
        self.assertEqual(at_routes.read_flow(Answering(flow.AT), 7), flow.AT)
        self.assertEqual(at_routes.read_flow(Answering(flow.STANDARD), 7),
                         flow.STANDARD)

    def test_a_conflicting_flow_reads_as_standard(self):
        source = Answering(error=flow.FlowError("conflict"))
        self.assertEqual(at_routes.read_flow(source, 7), flow.STANDARD)

    def test_a_source_without_a_flow_answers_empty(self):
        self.assertEqual(at_routes.read_flow(Silent(), 7), "")


def context(**changes):
    values = {
        "store": object(), "cfg": {},
        "at_verified": lambda t, c: False,
        "pm_needs_person": lambda *a, **k: None,
        "at_mode": lambda issue: True,
        "requirement_current": lambda index, thread: None,
        "record_verdict": lambda *a, **k: {},
        "frame_key": lambda t, c: "k",
        "announced": lambda *a: None,
        "mark_frame": lambda *a, **k: {},
        "question_url": lambda *a: "",
        "route_at_frame": lambda *a, **k: {},
        "note_undeliverable": lambda *a, **k: None,
        "supervisor_sid": lambda index=None: "",
        "route_action": lambda *a, **k: {},
        "dispatch": lambda *a, **k: {},
        "clear_route_refusal": lambda *a: None,
        "count_route_refusal": lambda *a, **k: None,
        "load_issue_sessions": dict,
        "thread_key": lambda issue: THREAD,
        "at_needs_answer": lambda *a: False,
        "fire_stall": lambda *a, **k: {},
        "source": Answering(flow.AT),
        "live": lambda: {7},
        "issue_state": lambda issue: "open",
        "at_sid": lambda thread: "session_at",
        "question_answered": lambda thread, cid: False,
    }
    values.update(changes)
    return at_routes.AtContext(**values)


class NeedsAnswer(unittest.TestCase):
    def test_a_live_open_registered_at_still_needs_an_answer(self):
        entry = {"issue": 7, "awaiting": True}
        self.assertTrue(at_routes.needs_answer(context(), {}, THREAD, entry))

    def test_a_standard_flow_issue_is_not_watched(self):
        entry = {"issue": 7, "awaiting": True}
        ctx = context(source=Answering(flow.STANDARD))
        self.assertFalse(at_routes.needs_answer(ctx, {}, THREAD, entry))

    def test_a_closed_issue_is_not_a_silence(self):
        entry = {"issue": 7, "awaiting": True}
        ctx = context(issue_state=lambda issue: "closed")
        self.assertFalse(at_routes.needs_answer(ctx, {}, THREAD, entry))

    def test_no_at_session_means_nobody_to_watch(self):
        entry = {"issue": 7, "awaiting": True}
        ctx = context(at_sid=lambda thread: "")
        self.assertFalse(at_routes.needs_answer(ctx, {}, THREAD, entry))

    def test_the_requirement_ready_state_ends_the_question(self):
        entry = {"issue": 7, "awaiting": True}
        ctx = context(requirement_current=lambda index, thread: {"status": "ready"})
        self.assertFalse(at_routes.needs_answer(ctx, {}, THREAD, entry))

    def test_the_at_verdict_is_what_ends_a_questions_hold(self):
        entry = {"issue": 7}
        index = {"at_verdicts": {THREAD: {"state": "questions",
                                          "comment_id": 91}}}
        ctx = context(question_answered=lambda thread, cid: cid == 91)
        self.assertTrue(at_routes.needs_answer(ctx, index, THREAD, entry))
        ctx_answered = context(question_answered=lambda thread, cid: False)
        self.assertFalse(at_routes.needs_answer(ctx_answered, index, THREAD, entry))

    def test_a_ready_verdict_ends_it_regardless_of_the_question(self):
        entry = {"issue": 7}
        index = {"at_verdicts": {THREAD: {"state": "ready"}}}
        self.assertFalse(at_routes.needs_answer(context(), index, THREAD, entry))


if __name__ == "__main__":
    unittest.main()
