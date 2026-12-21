"""The outbox state machine, exercised through public interfaces only.

Two entry points, one state machine: :class:`super_agent.store_outbox.StoreOutbox`
built on its own, and the same behaviour reached through ``Store``'s forwarders.
Nothing here reads a private member of either object.

The properties are the ones the move must not change: a second attempt never
overwrites the first record, ``in_flight`` is never replayed, ``waiting_person``
stays unfinished, and a damaged state file is refused on every path.

Run: ``python -m pytest tests/test_store_outbox.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import outbox_guard
from super_agent.store import Store, atomic_write_text
from super_agent.store_outbox import (
    OUTBOX_DONE,
    OUTBOX_IN_FLIGHT,
    OUTBOX_PREPARED,
    OUTBOX_UNCERTAIN,
    OUTBOX_WAITING,
    StoreOutbox,
    action_id,
)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def store(self, **kw) -> Store:
        return Store(self.root, **kw)

    def box(self, **kw) -> StoreOutbox:
        return StoreOutbox(state_path=self.root / "outbox_state.json",
                           history_path=self.root / "outbox.jsonl",
                           write_text=atomic_write_text, **kw)


class StoreComposition(Base):
    def test_the_composed_object_has_a_public_accessor(self):
        store = self.store()
        self.assertIsInstance(store.outbox, StoreOutbox)


class TheMachineRunsWithoutAStore(Base):
    def test_prepared_then_in_flight_then_done(self):
        box = self.box()
        aid = action_id("asg_1", "comment", "c1")
        prepared = box.begin(aid, verb="comment", kind="comment",
                             assignment_id="asg_1", input_ref="c1")
        self.assertEqual(prepared["status"], OUTBOX_PREPARED)
        self.assertEqual(box.attempted(aid), 1)
        self.assertEqual(box.action(aid)["status"], OUTBOX_PREPARED)

        box.mark_in_flight(aid)
        self.assertEqual(box.action(aid)["status"], OUTBOX_IN_FLIGHT)

        box.mark_done(aid, sid="s1")
        self.assertIsNone(box.action(aid), "done leaves the state file")

    def test_a_second_attempt_gets_a_suffix_and_keeps_the_first(self):
        box = self.box()
        base = action_id("asg_1", "send", "p1")
        first = box.begin(base, verb="send", assignment_id="asg_1",
                          input_ref="p1")
        box.mark_uncertain(first["action_id"], "timeout")
        second = box.begin(base, verb="send", assignment_id="asg_1",
                           input_ref="p1")
        self.assertEqual(second["action_id"], f"{base}#2")
        self.assertEqual(box.attempted(base), 2)
        self.assertEqual(box.action(first["action_id"])["status"],
                         OUTBOX_UNCERTAIN)

    def test_reuse_keeps_the_same_key_for_a_prepared_replay(self):
        box = self.box()
        base = action_id("asg_1", "comment", "c1")
        first = box.begin(base, verb="comment", assignment_id="asg_1",
                          input_ref="c1")
        again = box.begin(base, verb="comment", assignment_id="asg_1",
                          input_ref="c1", reuse=True)
        self.assertEqual(again["action_id"], first["action_id"])

    def test_recovery_never_replays_in_flight(self):
        box = self.box()
        prepared = box.begin(action_id("a", "comment", "1"), verb="comment")
        flying = box.begin(action_id("a", "comment", "2"), verb="comment")
        box.mark_in_flight(flying["action_id"])
        recovered = box.recover()
        self.assertEqual([r["action_id"] for r in recovered["replayable"]],
                         [prepared["action_id"]])
        self.assertEqual(recovered["moved_to_uncertain"], [flying["action_id"]])
        self.assertEqual([r["action_id"] for r in recovered["reconcile"]],
                         [flying["action_id"]])
        self.assertEqual(box.action(flying["action_id"])["status"],
                         OUTBOX_UNCERTAIN)

    def test_reconciled_waiting_person_is_not_queued_or_stuck(self):
        box = self.box(stale_s=0.0)
        aid = box.begin(action_id("a", "comment", "1"), verb="comment")
        box.mark_in_flight(aid["action_id"])
        box.mark_reconciling(aid["action_id"])
        box.mark_reconciled(aid["action_id"], OUTBOX_WAITING, "no probe")
        self.assertEqual([r["action_id"] for r in box.waiting_person()],
                         [aid["action_id"]])
        self.assertEqual(box.reconcile_queue(), [])
        self.assertEqual(box.stuck(), [])
        self.assertIn(aid["action_id"], box.unfinished())

    def test_the_history_row_carries_the_counter_and_the_status(self):
        box = self.box()
        aid = box.begin(action_id("a", "comment", "1"), verb="comment",
                        kind="comment")
        box.mark_in_flight(aid["action_id"])
        rows = [json.loads(line) for line in
                (self.root / "outbox.jsonl").read_text("utf-8").splitlines()
                if line.strip()]
        self.assertEqual([r["status"] for r in rows],
                         [OUTBOX_PREPARED, OUTBOX_IN_FLIGHT])
        self.assertTrue(all("external_actions_total" in r for r in rows))

    def test_prune_attempts_matches_the_prefix_literally(self):
        box = self.box()
        keep = box.begin("asg_1:bus_inject:9001", verb="bus_inject")
        box.begin("asg_1:archive:9001", verb="archive")
        pruned = box.prune_attempts("asg_1:archive:9001")
        self.assertEqual(pruned, ["asg_1:archive:9001"])
        self.assertEqual(box.attempted("asg_1:bus_inject:9001"), 1)
        self.assertEqual(box.attempted(keep["action_id"]), 1)


class AFaultIsRefusedOnEveryPath(Base):
    def break_state(self) -> None:
        (self.root / "outbox_state.json").write_text("{truncated",
                                                     encoding="utf-8")

    def test_a_damaged_file_refuses_read_and_write(self):
        box = self.box()
        box.begin(action_id("a", "comment", "1"), verb="comment")
        self.break_state()
        for call in (box.load_state, box.unfinished, box.reconcile_queue,
                     box.waiting_person, box.recover,
                     lambda: box.attempted("a:comment:1")):
            with self.subTest(call=call), \
                    self.assertRaises(outbox_guard.OutboxRefused):
                call()
        with self.assertRaises(outbox_guard.OutboxRefused):
            box.save_state({"version": 1, "actions": {}, "attempts": {}})

    def test_a_damaged_file_is_left_byte_for_byte(self):
        self.break_state()
        box = self.box()
        with self.assertRaises(outbox_guard.OutboxRefused):
            box.load_state()
        self.assertEqual((self.root / "outbox_state.json").read_text("utf-8"),
                         "{truncated")
        self.assertEqual(box.problem().count("outbox_state.json"), 1)

    def test_a_fresh_root_is_the_only_empty_state(self):
        box = self.box()
        self.assertEqual(box.load_state()["actions"], {})
        self.assertEqual(box.problem(), "")
        self.assertEqual(box.attempted("never:sent:1"), 0)


class StoreForwardsToTheSameObject(Base):
    def test_the_forwarders_reach_the_machine(self):
        store = self.store()
        aid = action_id("asg_1", "comment", "c1")
        store.begin_action(aid, verb="comment", kind="comment")
        self.assertEqual(store.action_attempted(aid), 1)
        store.mark_in_flight(aid)
        self.assertEqual(store.outbox_action(aid)["status"], OUTBOX_IN_FLIGHT)
        store.mark_done(aid)
        self.assertEqual(store.outbox_action(aid), None)
        self.assertEqual(store.unfinished_outbox(), {})

    def test_the_stale_threshold_is_a_live_property(self):
        store = self.store()
        aid = store.begin_action(action_id("a", "send", "1"), verb="send")
        store.mark_in_flight(aid["action_id"])
        store.outbox_stale_s = 0.0
        self.assertEqual(len(store.stuck_outbox()), 1)
        store.outbox_stale_s = 10_000.0
        self.assertEqual(store.stuck_outbox(), [])

    def test_the_history_bound_is_a_live_property(self):
        store = self.store(max_outbox_lines=50)
        store.max_outbox_lines = 3
        for i in range(9):
            store.log_outbox({"at": "t", "action_id": f"a-{i}",
                              "status": OUTBOX_DONE})
        self.assertTrue((self.root / "outbox.jsonl.1").is_file())

    def test_the_state_file_is_the_one_the_store_names(self):
        store = self.store()
        store.begin_action(action_id("a", "comment", "1"), verb="comment")
        raw = json.loads(store.outbox_state_path.read_text("utf-8"))
        self.assertEqual(len(raw["actions"]), 1)


if __name__ == "__main__":
    unittest.main()
