"""#174: a rotation handoff must reach a session, and the role must be the real one.

The defect this file pins, in both halves:

* ``rotation.md`` §6.1 step 4 promises the engine sends a frame per rotation
  comment; every one of the three actions read ``not_needed``, so a real
  ``--do 交接完成 --notify supervisor-<key>`` produced ``envelope.none`` and the
  supervisor learned about the finished handoff from the user.
* the coverage table folded every long-lived prefix into ``worker``, so the same
  comment was recorded as ``role: "worker"`` - a scout's handoff filed under
  somebody else's name.

Six properties, mapped to the ticket's hard criteria:

1. ``交接完成`` from an assistant is typed, not ``not_needed`` .... ``TheMatrix``
2. ``交接就绪``/``交接要求`` likewise ....................... ``TheMatrix``
3. a one-shot worker's ``交接*`` stays silent ................ ``TheMatrix``
4. the frame reaches the session the title names ............. ``TheFrame``
5. ``scout-`` etc. are recorded under their own role .......... ``TheRole``
6. ``No Notify``, a forged author, and a self-ring stay quiet . ``TheGates``

The tests drive a real ``Engine`` with a fake bus (``iss165_support.LiveEngine``)
so the assertions are about what left the process, not a stand-in's opinion.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from iss165_support import KEY, PM, REPO, SUPERVISOR, WORKER, LiveEngine, line

from super_agent import envelope, envelope_actions
from super_agent.engine_parts import rotation_route

SCOUT = "scout-20261201-b8949347"
NEW_SCOUT = "scout-20261201-0ca928f3"


def title(who: str, action: str, notify: str = SUPERVISOR,
          cid: str = "7309741871") -> str:
    return f"[{who}]-[{action}]-[{notify}]-[lwa]-[{cid}] x"


class TheMatrix(unittest.TestCase):
    """Criteria 1-3: three actions typed for the roles that own them."""

    def test_an_assistant_handoff_is_typed(self):
        self.assertEqual(envelope_actions.classify(SCOUT, "交接完成")["type"],
                         "rotation_done")
        self.assertEqual(envelope_actions.classify(SCOUT, "交接就绪")["type"],
                         "rotation_ready")

    def test_the_supervisor_orders_and_the_new_session_reports(self):
        self.assertEqual(
            envelope_actions.classify(SUPERVISOR, "交接要求")["type"],
            "rotation_request")
        self.assertEqual(
            envelope_actions.classify(SUPERVISOR, "交接就绪")["type"],
            "rotation_ready")

    def test_a_pm_rotates_too(self):
        # ``rotation.md`` §1: PM and the long-lived roles share the pipeline.
        self.assertEqual(envelope_actions.classify(PM, "交接完成")["type"],
                         "rotation_done")

    def test_a_qa_rotates_too(self):
        # #174 round 2, QA cid 7316251721 P0. ``AGENTS.md`` §2 lists ``qa`` among
        # the long-lived roles, and ``rotation.md`` §6.1 steps 3/6 have the old
        # and new sessions each post one of these two lines. Both used to read
        # ``not_needed``, so a QA rotation rang nobody.
        qa_key = "qa-lwa-standing-601b465e"
        self.assertEqual(envelope_actions.classify(qa_key, "交接就绪")["type"],
                         "rotation_ready")
        self.assertEqual(envelope_actions.classify(qa_key, "交接完成")["type"],
                         "rotation_done")

    def test_the_pm_reports_ready_as_well_as_done(self):
        # ``rotation.md`` §6.1 step 3: the outgoing session - a PM included -
        # announces 交接就绪. Its cell used to have no type at all.
        self.assertEqual(envelope_actions.classify(PM, "交接就绪")["type"],
                         "rotation_ready")

    def test_no_role_specific_override_table_can_undo_the_matrix(self):
        # Round 1's ``_ASSISTANT_OVERRIDES`` covered scout/… but not qa, and
        # adding qa to it would have reverted whatever the matrix said for it.
        # The table is gone; a QA verdict stays a review.
        self.assertFalse(hasattr(envelope_actions, "_ASSISTANT_OVERRIDES"))
        self.assertEqual(envelope_actions.classify("qa-x", "退回")["type"],
                         "review")

    def test_a_one_shot_worker_still_needs_no_envelope(self):
        # ``rotation.md`` §8: a ``wk-`` worker neither rotates nor hands off.
        info = envelope_actions.classify(WORKER, "交接完成")
        self.assertEqual(info["type"], "")
        self.assertEqual(info["kind"], envelope_actions.NOT_NEEDED)

    def test_the_one_shot_exemption_does_not_leak_to_other_actions(self):
        # The exemption is scoped to the rotation types; a ``wk-`` worker's
        # ordinary cells answer exactly as before.
        self.assertEqual(envelope_actions.classify(WORKER, "完工")["type"],
                         "delivery")
        self.assertEqual(envelope_actions.classify(WORKER, "接单")["kind"],
                         envelope_actions.NOT_NEEDED)

    def test_an_assistant_may_not_order_its_own_rotation(self):
        # The same shape as a worker's ``裁决``: one word must not start a rotation.
        info = envelope_actions.classify(SCOUT, "交接要求")
        self.assertEqual(info["type"], "")
        self.assertEqual(info["kind"], envelope_actions.FORBIDDEN)

    def test_the_twelve_by_four_matrix_still_means_what_it_meant(self):
        # #165 边界: only the rotation cells change, and the table's shape does not.
        self.assertEqual(len(envelope_actions.coverage()), 12 * 4)
        for action, want in (("完工", "delivery"), ("退回", "supervisor_reject"),
                             ("收口", "supervisor_close"),
                             ("派单", "supervisor_dispatch")):
            self.assertEqual(envelope_actions.cell("supervisor", action), want)

    def test_the_three_types_are_registered(self):
        # A type the envelope's closed set does not know is refused outright.
        for kind in ("rotation_request", "rotation_ready", "rotation_done"):
            self.assertIn(kind, envelope.TYPES)


class OneSetNotThree(unittest.TestCase):
    """#174 r3, QA cid 7317975667 P1: one ``ROTATION_TYPES``, bound by ``is``.

    Round 2 spelled the same frozenset in ``envelope_actions`` and
    ``rotation_route``, each commented that the two agreed, and nothing asserted
    it. QA drifted the route copy and got **zero frames and zero log lines** for
    every rotation comment - the breakage #174 exists to remove, silent again.

    An equality assertion would not be enough: two equal literals are what the
    defect looked like. ``is`` fails the moment anyone re-declares the set.
    """

    def test_one_definition_two_readers(self):
        # ``envelope_actions`` owns the set; the route imports that same object
        # (SR 落点更正 cid 7318355789: not ``envelope.py``, which is already
        # over its size baseline).
        self.assertIs(envelope_actions.ROTATION_TYPES,
                      rotation_route.ROTATION_TYPES)
        self.assertFalse(hasattr(envelope, "ROTATION_TYPES"),
                         "落点变更后 envelope.py 不该再有这个常量")

    def test_the_set_is_derived_from_the_closed_vocabulary(self):
        # Derived from ``envelope.TYPES``, so the names stay registered there and
        # a second edit is never needed - and a typo cannot pass.
        self.assertEqual(envelope_actions.ROTATION_TYPES,
                         frozenset({"rotation_request", "rotation_ready",
                                    "rotation_done"}))
        self.assertTrue(envelope_actions.ROTATION_TYPES <= set(envelope.TYPES))

    def test_a_drifted_route_set_is_detected(self):
        # The exact probe QA ran in round 2, re-run here: re-declare the route's
        # set as a literal and confirm (a) the identity guard would be red, and
        # (b) the failure it prevents is real - ``rotation_kind`` answers ``""``
        # for a ``交接完成``, i.e. zero frames and zero log lines.
        with mock.patch.object(rotation_route, "ROTATION_TYPES",
                               frozenset({"rotation_ready"})):
            self.assertIsNot(envelope_actions.ROTATION_TYPES,
                             rotation_route.ROTATION_TYPES,
                             "副本一旦存在，is 断言必须说红")
            self.assertEqual(
                rotation_route.rotation_kind({"type": "rotation_done"}), "",
                "这就是 QA 实测的静默丢帧")
        self.assertIs(envelope_actions.ROTATION_TYPES,
                      rotation_route.ROTATION_TYPES)

    def test_a_name_outside_the_shared_set_is_refused(self):
        self.assertEqual(rotation_route.rotation_kind({"type": "note"}), "")
        self.assertEqual(rotation_route.rotation_kind({"type": "rotation_done"}),
                         "rotation_done")


class TheDocstringMatchesTheMatrix(unittest.TestCase):
    """#174 r5 (SR cid 7327553689, QA r4 cid 7318747408): prose must not lie.

    Round 3 rewrote the ``not_needed`` paragraph into per-cell claims without
    checking them against ``coverage()``, and produced two false statements: a
    one-shot ``wk-`` key's ``交接要求`` described as needing no envelope (it is
    ``forbidden``), and ``交接就绪`` pinned to ``not_needed`` (it is
    ``rotation_ready``). No code reads the paragraph, so nothing caught it.

    These assertions pin the facts the paragraph states, so the next wording
    change has a failing test instead of a reviewer.
    """

    def test_the_not_needed_count_and_its_rotation_member(self):
        rows = [r for r in envelope_actions.coverage()
                if r["cell"] == envelope_actions.NOT_NEEDED]
        self.assertEqual(len(rows), 17, "docstring 写的就是 17 格")
        rotation = {(r["action"], r["role"]) for r in rows
                    if r["action"].startswith("交接")}
        self.assertEqual(rotation, {("交接完成", "supervisor")},
                         "交接类 not_needed 只有这一格")

    def test_the_cells_the_docstring_lists_are_exactly_the_not_needed_ones(self):
        rows = [r for r in envelope_actions.coverage()
                if r["cell"] == envelope_actions.NOT_NEEDED]
        by_action = {}
        for row in rows:
            by_action.setdefault(row["action"], set()).add(row["role"])
        self.assertEqual(by_action["接单"], {"supervisor", "pm", "qa", "worker"})
        self.assertEqual(by_action["已归档"], {"supervisor", "pm", "qa", "worker"})
        self.assertEqual(by_action["收口"], {"pm", "qa", "worker"})
        self.assertEqual(by_action["告警"], {"qa", "worker"})
        self.assertEqual(by_action["派单"], {"qa", "worker"})
        self.assertEqual(by_action["调试"], {"qa"})

    def test_the_four_sentences_the_reviewer_probed(self):
        # QA r4's exact reproduction, kept as assertions.
        self.assertEqual(envelope_actions.classify("wk-x-1", "交接要求")["kind"],
                         envelope_actions.FORBIDDEN)
        self.assertEqual(envelope_actions.cell("worker", "交接要求"),
                         envelope_actions.FORBIDDEN)
        self.assertEqual(envelope_actions.cell("supervisor", "交接就绪"),
                         "rotation_ready")
        self.assertEqual(envelope_actions.cell("supervisor", "交接完成"),
                         envelope_actions.NOT_NEEDED)

    def test_a_one_shot_worker_is_exempt_but_not_in_the_table(self):
        # The docstring says these two are not among the 17 because ``_resolve``
        # answers them, not because the matrix does.
        for action in ("交接完成", "交接就绪"):
            with self.subTest(action=action):
                self.assertEqual(
                    envelope_actions.classify("wk-x-1", action)["kind"],
                    envelope_actions.NOT_NEEDED)
                self.assertEqual(envelope_actions.cell("worker", action),
                                 "rotation_" + ("done" if action == "交接完成"
                                                else "ready"))


class TheRole(unittest.TestCase):
    """Criterion 2: ``scout-`` is a scout, not a worker."""

    def test_every_long_lived_prefix_is_its_own_role(self):
        for key, want in ((SCOUT, "scout"), ("steward-x", "steward"),
                          ("auditor-x", "auditor"), ("reviewer-x", "reviewer"),
                          ("analyst-x", "analyst"), ("planner-x", "planner"),
                          ("qa-x", "qa"), ("wk-x", "worker")):
            with self.subTest(key=key):
                self.assertEqual(envelope_actions.role_name(key), want)

    def test_the_envelope_records_the_real_role(self):
        env = envelope.legacy_map(title(SCOUT, "交接完成"), repo=REPO, issue=174,
                                  cid=7309741871)
        self.assertEqual(env["declared_role"], "scout")

    def test_the_identity_table_has_one_owner(self):
        # Two copies of "which role is this prefix" would let one answer
        # ``scout`` while the other still said ``worker``.
        from super_agent import sessionkeys
        self.assertIs(envelope.PREFIX_ROLES, sessionkeys.EXACT_ROLES)
        self.assertIn("planner", envelope.FROM_ROLES)


class TheFrame(unittest.TestCase):
    """Criterion 3: the frame reaches the session the title names."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss174f_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions[SCOUT] = {"id": "session_scout_live"}
        sessions[NEW_SCOUT] = {"id": "session_scout_new"}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")
        self.index = {}

    def _wake(self, body: str, cid: int = 7309741871,
              session_key: str = SCOUT) -> str:
        env = envelope.legacy_map(body, repo=REPO, issue=174, cid=cid)
        comment = {"id": cid, "body": body, "session_key": session_key}
        return rotation_route.wake(self.live.engine, self.index, KEY, 174,
                                   comment, env)

    def test_a_finished_handoff_rings_the_supervisor(self):
        self.assertEqual(self._wake(title(SCOUT, "交接完成")), "tracked")
        self.assertEqual(len(self.live.sent), 1)
        event, payload = self.live.sent[0]
        self.assertEqual(event, "event.agent.supervisor")
        self.assertEqual(payload["sid"], "session_supervisor_live")
        self.assertIn("交接完成", payload["text"])

    def test_the_ready_new_session_is_ringable_too(self):
        self._wake(title(NEW_SCOUT, "交接就绪"), cid=7309741872,
                   session_key=NEW_SCOUT)
        self.assertEqual(self.live.sent[0][1]["sid"], "session_supervisor_live")

    def test_the_order_reaches_the_assistant(self):
        # The other direction: the supervisor orders, the assistant is rung.
        body = title(SUPERVISOR, "交接要求", notify=SCOUT)
        self._wake(body, cid=7309741873, session_key=SUPERVISOR)
        self.assertEqual(self.live.sent[0][1]["sid"], "session_scout_live")

    def _wake_as(self, key: str, sid: str, action: str,
                 cid: int = 7309741890) -> str:
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions[key] = {"id": sid}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")
        return self._wake(title(key, action), cid=cid, session_key=key)

    def test_a_qa_rotation_rings_the_supervisor(self):
        # #174 round 2 P0: ``qa`` is a long-lived role (``AGENTS.md`` §2) and its
        # rotation posts the same two lines. Both used to leave ``frames=0``.
        self._wake_as("qa-lwa-standing-601b465e", "session_qa_live",
                      "交接完成", cid=7309741891)
        self.assertEqual(self.live.sent[0][1]["sid"],
                         "session_supervisor_live")
        self.assertIn("交接完成", self.live.sent[0][1]["text"])

    def test_a_pm_announcing_ready_rings_the_supervisor(self):
        self._wake_as("pm-lwa-12345678", "session_pm_live", "交接就绪",
                      cid=7309741892)
        self.assertEqual(self.live.sent[0][1]["sid"],
                         "session_supervisor_live")

    def test_an_unreadable_recipient_prefix_is_not_called_the_supervisor(self):
        # QA cid 7316251721 另记: a fallback of ``"supervisor"`` would label a
        # frame with a role the engine never verified. The frame still goes out -
        # a missing label must not cost a rotation its notification.
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions["watch-abc12345"] = {"id": "session_watch"}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")
        self._wake(title(SCOUT, "交接完成", notify="watch-abc12345"),
                   cid=7309741893)
        self.assertEqual(self.live.sent[0][1]["sid"], "session_watch")
        states = [json.loads(row).get("state") for row in
                  self.live.engine.store.events_path.read_text(
                      encoding="utf-8").splitlines()
                  if row.strip() and json.loads(row).get(
                      "type") == "route.rotation_frame"]
        self.assertIn("unnamed_role", states)
        self.assertIn("dispatched", states)

    def test_the_same_comment_is_sent_at_most_once(self):
        self._wake(title(SCOUT, "交接完成"), cid=7309741874)
        self._wake(title(SCOUT, "交接完成"), cid=7309741874)
        self.assertEqual(len(self.live.sent), 1)

    def test_the_dispatched_row_is_named(self):
        self._wake(title(SCOUT, "交接完成"), cid=7309741875)
        kinds = [json.loads(row).get("state") for row in
                 self.live.engine.store.events_path.read_text(
                     encoding="utf-8").splitlines()
                 if row.strip() and
                 json.loads(row).get("type") == "route.rotation_frame"]
        self.assertEqual(kinds, ["dispatched"])


class TheGates(unittest.TestCase):
    """Criterion 6: the three quiet answers, and the one that is a fault."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss174g_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions[SCOUT] = {"id": "session_scout_live"}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")
        self.index = {}

    def _wake(self, body: str, cid: int = 7309741880,
              session_key: str = SCOUT) -> None:
        env = envelope.legacy_map(body, repo=REPO, issue=174, cid=cid)
        rotation_route.wake(self.live.engine, self.index, KEY, 174,
                            {"id": cid, "body": body,
                             "session_key": session_key}, env)

    def test_no_notify_sends_nothing_and_files_nothing(self):
        self._wake(title(SCOUT, "交接完成", notify="No Notify"))
        self.assertEqual(self.live.sent, [])
        self.assertEqual((self.index.get("issues", {}).get(KEY) or {}).get(
            "needs_person") or [], [])

    def test_a_comment_with_no_session_key_sends_nothing(self):
        # A body-only claim is the shape §6 forbids; the title is text.
        env = envelope.legacy_map(title(SCOUT, "交接完成"), repo=REPO, issue=174,
                                  cid=7309741881)
        rotation_route.wake(self.live.engine, self.index, KEY, 174,
                            {"id": 7309741881,
                             "body": title(SCOUT, "交接完成")}, env)
        self.assertEqual(self.live.sent, [])

    def test_a_key_that_resolves_to_nobody_is_refused(self):
        # ``workflow`` is not a live session; signing a frame with it would put
        # a plausible name on a message nobody can trace back.
        self._wake(title("workflow-x", "交接完成"), session_key="workflow-x")
        self.assertEqual(self.live.sent, [])

    def test_an_unresolved_recipient_leaves_a_person_row(self):
        # A rotation that forgot ``sessions_ledger set`` must be visible: the
        # new session exists only in the operator's head.
        self._wake(title(SCOUT, "交接完成", notify="scout-gone-99999999"))
        self.assertEqual(self.live.sent, [])
        rows = (self.index.get("issues", {}).get(KEY) or {}).get(
            "needs_person") or []
        self.assertTrue(rows, "收件人解析不到必须落一行")
        self.assertIn("scout-gone", rows[0]["detail"])

    def test_ringing_the_author_is_a_loop(self):
        # A handoff report addressed to itself is the loop #140 closed.
        self._wake(title(SCOUT, "交接完成", notify=SCOUT))
        self.assertEqual(self.live.sent, [])

    def test_a_silent_action_does_not_produce_a_frame(self):
        # ``已归档`` is on the silent list; it must not start ringing.
        self._wake(title(SCOUT, "已归档", notify=SUPERVISOR))
        self.assertEqual(self.live.sent, [])


class NotADelivery(unittest.TestCase):
    """The handoff must not spend delivery quota or match an assignment."""

    def test_a_handoff_is_not_parsed_as_a_delivery(self):
        from super_agent import markers
        self.assertIsNone(markers.parse_delivery(title(SCOUT, "交接完成")))
        self.assertIsNone(markers.parse_review(title(SCOUT, "交接完成")))

    def test_a_worker_delivery_is_still_a_delivery(self):
        from super_agent import markers
        self.assertIsNotNone(markers.parse_delivery(line(WORKER, "完工")))


if __name__ == "__main__":
    unittest.main()
