"""Public-input tests for the external-action counter, now beside the outbox.

The counter is the total every outbox history row reports, so it belongs to the
state machine rather than to ``Store``'s general state. The properties a move
must not change: an unreadable or non-object file reads as zero, the write is
one atomic replacement, ``bump`` adds and stamps, and an injected reader (the
compatibility path) still wins over the file.

Run: ``python -m pytest tests/test_p4_7_outbox_counters.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent.store import Store
from super_agent.store_outbox import StoreOutbox


def write_text(path: Path, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def box(self, **kw) -> StoreOutbox:
        return StoreOutbox(state_path=self.root / "outbox_state.json",
                           history_path=self.root / "outbox.jsonl",
                           counters_path=self.root / "counters.json",
                           write_text=write_text, **kw)


class ReadShape(Base):
    def test_a_missing_file_is_zero(self):
        self.assertEqual(self.box().load_counters(),
                         {"external_actions": 0})

    def test_a_damaged_file_is_zero_not_an_error(self):
        (self.root / "counters.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(self.box().load_counters(),
                         {"external_actions": 0})

    def test_a_non_object_is_zero(self):
        (self.root / "counters.json").write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(self.box().load_counters(),
                         {"external_actions": 0})

    def test_a_partial_document_gets_the_counter_defaulted(self):
        (self.root / "counters.json").write_text('{"other": 7}',
                                                 encoding="utf-8")
        data = self.box().load_counters()
        self.assertEqual(data["external_actions"], 0)
        self.assertEqual(data["other"], 7)


class Bump(Base):
    def test_bump_adds_and_stamps(self):
        box = self.box()
        self.assertEqual(box.bump_external_actions(), 1)
        self.assertEqual(box.bump_external_actions(2), 3)
        stored = json.loads((self.root / "counters.json").read_text("utf-8"))
        self.assertEqual(stored["external_actions"], 3)
        self.assertTrue(stored["last_external_at"])

    def test_bump_survives_a_fresh_object_reading_the_same_file(self):
        self.box().bump_external_actions()
        self.assertEqual(self.box().load_counters()["external_actions"], 1)


class InjectedReaderWins(Base):
    def test_an_explicit_reader_is_the_compatibility_path(self):
        box = self.box(external_actions=lambda: 42)
        self.assertEqual(box.external_actions(), 42)

    def test_without_a_reader_the_file_is_the_source(self):
        box = self.box()
        (self.root / "counters.json").write_text('{"external_actions": 5}',
                                                 encoding="utf-8")
        self.assertEqual(box.external_actions(), 5)

    def test_the_history_row_reports_the_injected_total(self):
        box = self.box(external_actions=lambda: 9)
        row = box.begin("a:comment:1", verb="comment")
        history = [json.loads(line) for line in
                   (self.root / "outbox.jsonl").read_text("utf-8").splitlines()
                   if line.strip()]
        self.assertEqual(row["action_id"], "a:comment:1")
        self.assertEqual(history[0]["external_actions_total"], 9)


class StoreForwards(Base):
    def test_the_store_counter_forwarders_reach_the_same_file(self):
        store = Store(self.root)
        self.assertEqual(store.load_counters()["external_actions"], 0)
        self.assertEqual(store.bump_external_actions(), 1)
        self.assertEqual(store.load_counters()["external_actions"], 1)
        store.save_counters({"external_actions": 7})
        self.assertEqual(store.load_counters()["external_actions"], 7)
        self.assertEqual(store.outbox.load_counters()["external_actions"], 7)

    def test_the_history_row_through_the_store_reads_the_store_file(self):
        store = Store(self.root)
        store.bump_external_actions(4)
        store.begin_action("a:comment:2", verb="comment")
        rows = [json.loads(line) for line in
                (self.root / "outbox.jsonl").read_text("utf-8").splitlines()
                if line.strip()]
        self.assertEqual(rows[-1]["external_actions_total"], 4)

    def test_the_counter_file_is_the_one_the_store_names(self):
        store = Store(self.root)
        store.bump_external_actions()
        self.assertTrue(store.counters_path.is_file())
        self.assertEqual(json.loads(store.counters_path.read_text("utf-8"))
                         ["external_actions"], 1)


if __name__ == "__main__":
    unittest.main()
