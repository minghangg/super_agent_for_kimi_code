"""P4-7: the role-session key tables are functions over an explicit context.

What these cases pin is the **seam** the move created, and the four rules the
tables exist for:

* the context is the whole input - a plain stub drives every branch, so nothing
  reaches back into the engine;
* an unreadable ``sessions.json`` keeps the explicit binding and reports the
  problem; it never reads as "nobody holds a key";
* the PM fallback needs a scope of *this* thread, and no scope means the map is
  not even read;
* the AT sid is this thread's own binding, and an archived session is no
  recipient.

The engine forwarders are pinned by ``test_engine_at_verdict``,
``test_at_binding_e2e``, ``test_at_requirement_engine`` and the instance-level
overrides in ``iss165_support``. These cases pin the module boundary only: they
drive the public DTOs, never an ``Engine`` instance.

Run: ``python -m pytest tests/test_p4_7_role_sessions.py -q``
"""
from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from super_agent.engine_parts import role_sessions as rs

THREAD = "owner/demo#1"


class _Ctx:
    """A stub context: every seam is a recorded callable with a default."""

    def __init__(self, *, ledger=None, entry=None, map_=None, state=None,
                 problems=None, projects=None, archived=None, live=None):
        self.ledger = ledger or {}
        self.entry = entry or {}
        self.map_ = map_ if map_ is not None else ({}, "")
        self.state = state or {}
        self.problems = problems if problems is not None else []
        self.projects = projects or {}
        self.archived = set(archived or ())
        self.live = live
        self.map_calls = 0
        self._ctx = None

    def ctx(self) -> rs.RoleSessionContext:
        if self._ctx is None:
            self._ctx = rs.RoleSessionContext(
                load_issue_sessions=lambda: self.ledger,
                issue_session_entry=lambda thread: self.entry,
                session_map=self.session_map,
                session_state=lambda: self.state,
                log_problem=lambda where, problem: self.problems.append(
                    (where, problem)),
                scopes=lambda thread: rs.thread_scopes(self._ctx, thread),
                project_for_repo=lambda repo: self.projects.get(repo),
                project_for=lambda issue: self.projects.get(issue),
                sid_archived=lambda sid: sid in self.archived,
                live_archived=self.live)
        return self._ctx

    def session_map(self, path=None):
        self.map_calls += 1
        return self.map_


class TheContextIsTheWholeInput(unittest.TestCase):
    def test_the_context_is_frozen_and_so_is_the_result(self):
        ctx = _Ctx().ctx()
        with self.assertRaises(FrozenInstanceError):
            ctx.session_state = dict
        keys = rs.RoleKeys(frozenset({"qa-x-3f7c1a90"}))
        with self.assertRaises(FrozenInstanceError):
            keys.keys = frozenset()

    def test_as_set_returns_a_copy(self):
        keys = rs.RoleKeys(frozenset({"qa-x-3f7c1a90"}))
        out = keys.as_set()
        out.add("qa-y-3f7c1a90")
        self.assertEqual(keys.as_set(), {"qa-x-3f7c1a90"})

    def test_an_empty_problem_writes_no_row(self):
        rows = []
        rs.log_map_problem(rows.append, "2026-12-09T00:00:00+00:00",
                           "_qa_session_keys", "")
        self.assertEqual(rows, [])

    def test_a_problem_writes_one_named_row(self):
        rows = []
        rs.log_map_problem(rows.append, "2026-12-09T00:00:00+00:00",
                           "_qa_session_keys", "sessions.json 读不出：x")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "session_map.unreadable")
        self.assertEqual(rows[0]["where"], "_qa_session_keys")


class QaKeys(unittest.TestCase):
    def test_the_explicit_binding_answers_without_a_project(self):
        stub = _Ctx(ledger={THREAD: {"qa": {"name": "qa-iss-1"}}},
                    map_=({"qa-demo-3f7c1a90": {"id": "s1"}}, ""),
                    state={"released": [], "sessions": {}})
        keys = rs.qa_keys(stub.ctx(), THREAD)
        self.assertEqual(keys.as_set(), {"qa-iss-1", "qa-demo-3f7c1a90"})
        self.assertEqual(keys.problem, "")

    def test_an_unreadable_map_keeps_the_binding_and_reports_the_fault(self):
        stub = _Ctx(ledger={THREAD: {"qa": {"name": "qa-iss-1"}}},
                    map_=({}, "sessions.json 解析失败（ValueError）"))
        keys = rs.qa_keys(stub.ctx(), THREAD)
        self.assertEqual(keys.as_set(), {"qa-iss-1"},
                         "an unreadable map must not empty a bound thread")
        self.assertTrue(keys.problem)
        self.assertEqual(stub.problems, [("_qa_session_keys", keys.problem)])

    def test_a_released_key_and_an_archived_session_are_dropped(self):
        stub = _Ctx(map_=({"qa-a-3f7c1a90": {"id": "s1"},
                           "qa-b-3f7c1a90": {"id": "s2"}}, ""),
                    state={"released": ["qa-a-3f7c1a90"],
                           "sessions": {"s2": {"archived": True}}})
        self.assertEqual(rs.qa_keys(stub.ctx(), THREAD).as_set(), set())


class PmKeys(unittest.TestCase):
    def test_a_guessable_key_is_not_a_pm_key(self):
        stub = _Ctx(map_=({"pm-demo-20261116": {"id": "s1"}}, ""),
                    state={"released": [], "sessions": {}},
                    projects={"demo": "demo"})
        self.assertEqual(rs.pm_keys(stub.ctx(), THREAD).as_set(), set())

    def test_a_scoped_random_tailed_key_matches(self):
        stub = _Ctx(map_=({"pm-demo-3f7c1a90": {"id": "s1"}}, ""),
                    state={"released": [], "sessions": {}},
                    projects={"demo": "demo"})
        self.assertEqual(rs.pm_keys(stub.ctx(), THREAD).as_set(),
                         {"pm-demo-3f7c1a90"})

    def test_another_projects_key_does_not_match(self):
        stub = _Ctx(map_=({"pm-other-3f7c1a90": {"id": "s1"}}, ""),
                    state={"released": [], "sessions": {}},
                    projects={"demo": "demo"})
        self.assertEqual(rs.pm_keys(stub.ctx(), THREAD).as_set(), set())

    def test_no_scope_means_the_map_is_not_read(self):
        stub = _Ctx(map_=({"pm-x-3f7c1a90": {"id": "s1"}}, ""),
                    entry={"pm": {"name": "pm-bound"}})
        keys = rs.pm_keys(stub.ctx(), "bare-thread")
        self.assertEqual(keys.as_set(), {"pm-bound"})
        self.assertEqual(stub.map_calls, 0,
                         "an unscoped thread has no fallback to look for")

    def test_an_unreadable_map_keeps_the_entry_and_reports_the_fault(self):
        stub = _Ctx(map_=({}, "sessions.json 顶层不是对象"),
                    entry={"pm": {"name": "pm-bound", "session": "session_pm"}},
                    projects={"demo": "demo"})
        keys = rs.pm_keys(stub.ctx(), THREAD)
        self.assertEqual(keys.as_set(), {"pm-bound", "session_pm"})
        self.assertEqual(stub.problems, [("_pm_session_keys", keys.problem)])


class AtKeys(unittest.TestCase):
    def test_an_archived_bound_session_is_dropped_from_the_binding(self):
        stub = _Ctx(entry={"at": {"name": "at-demo-3f7c1a90",
                                  "session": "session_at"}},
                    map_=({}, ""), archived={"session_at"})
        self.assertEqual(rs.at_keys(stub.ctx(), THREAD).as_set(), set())

    def test_a_live_bound_session_answers(self):
        stub = _Ctx(entry={"at": {"name": "at-demo-3f7c1a90",
                                  "session": "session_at"}},
                    map_=({}, ""))
        self.assertEqual(rs.at_keys(stub.ctx(), THREAD).as_set(),
                         {"at-demo-3f7c1a90", "session_at"})

    def test_the_server_read_back_applies_only_when_a_session_api_exists(self):
        data = ({"at-demo-3f7c1a90": {"id": "session_at"}}, "")
        without = _Ctx(map_=data, state={"released": [], "sessions": {}})
        self.assertEqual(rs.at_keys(without.ctx(), THREAD).as_set(),
                         {"at-demo-3f7c1a90"})
        with_api = _Ctx(map_=data, state={"released": [], "sessions": {}},
                        live=lambda sid: True)
        self.assertEqual(rs.at_keys(with_api.ctx(), THREAD).as_set(), set())

    def test_a_key_that_only_starts_with_at_is_not_an_at_key(self):
        stub = _Ctx(map_=({"attachment-xyz": {"id": "s1"},
                           "atlas": {"id": "s2"}}, ""),
                    state={"released": [], "sessions": {}})
        self.assertEqual(rs.at_keys(stub.ctx(), THREAD).as_set(), set())

    def test_an_unreadable_map_keeps_the_binding_and_reports_the_fault(self):
        stub = _Ctx(entry={"at": {"name": "at-demo-3f7c1a90",
                                  "session": "session_at"}},
                    map_=({}, "sessions.json 读不出：x"))
        keys = rs.at_keys(stub.ctx(), THREAD)
        self.assertEqual(keys.as_set(), {"at-demo-3f7c1a90", "session_at"})
        self.assertEqual(stub.problems, [("_at_session_keys", keys.problem)])


class AtSid(unittest.TestCase):
    def test_only_this_threads_own_binding_counts(self):
        stub = _Ctx(entry={}, map_=({"at-aaa-7d3e9b21": {"id": "session_a"}}, ""))
        self.assertEqual(rs.at_sid(stub.ctx(), THREAD), "",
                         "no binding means no recipient, not somebody else's")

    def test_the_bound_session_is_the_recipient(self):
        stub = _Ctx(entry={"at": {"session": "session_at"}})
        self.assertEqual(rs.at_sid(stub.ctx(), THREAD), "session_at")

    def test_an_archived_binding_is_no_recipient(self):
        stub = _Ctx(entry={"at": {"session": "session_at"}},
                    archived={"session_at"})
        self.assertEqual(rs.at_sid(stub.ctx(), THREAD), "")

    def test_a_name_without_a_session_is_no_recipient(self):
        stub = _Ctx(entry={"at": {"name": "at-demo-3f7c1a90"}})
        self.assertEqual(rs.at_sid(stub.ctx(), THREAD), "")


class ThreadScopes(unittest.TestCase):
    def test_the_repo_short_name_and_the_project_both_count(self):
        stub = _Ctx(projects={"owner/demo": "Demo Project"})
        self.assertEqual(rs.thread_scopes(stub.ctx(), THREAD),
                         {"demo", "demo project"})

    def test_a_digit_only_scope_is_dropped(self):
        stub = _Ctx(projects={"64": "64"})
        self.assertEqual(rs.thread_scopes(stub.ctx(), "64"), set())

    def test_a_bare_number_thread_still_gets_its_project(self):
        stub = _Ctx(projects={64: "demo"})
        self.assertEqual(rs.thread_scopes(stub.ctx(), "64"), {"demo"})


if __name__ == "__main__":
    unittest.main()
