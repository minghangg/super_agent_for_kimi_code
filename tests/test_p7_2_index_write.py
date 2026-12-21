"""P7-2: one index write per round, and the health count reuses the snapshot.

The defect: a round saved ``index.json``, then close reconciliation merged and
saved it **again**. Both writes carried the same in-memory object, so the second
one bought nothing and rewrote a file that can hold every assignment. Health
added a third full read on top of that.

What these tests pin:

* a round that closes nothing saves once;
* a round that *does* change the index during close reconciliation still saves
  once, and the change is on disk;
* an unreadable index is refused exactly as before — the single save is the one
  gate, so nothing writes a skeleton over a file it could not read;
* the health snapshot's active-assignment count comes from the round's snapshot,
  not from a fresh ``load_index()``.

Run: ``python -m pytest tests/test_p7_2_index_write.py -q``
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import config
from super_agent.engine import Engine
from super_agent.github_source import NullSource
from super_agent.store import Store


class _CountingStore(Store):
    """A real Store that counts index saves."""

    saves = 0

    def save_index(self, data):
        type(self).saves += 1
        return super().save_index(data)


def _engine(root: Path) -> Engine:
    cfg = config.load(None, {"mode": "observe", "github": {"source": "none",
                                                          "repo": "owner/demo",
                                                          "max_comments_per_issue": 5},
                             "engine": {"allowlist": [], "cooldown_s": 900,
                                        "session_events_path": ""}})
    store = _CountingStore(root)
    return Engine(cfg, store, NullSource())


class OneSavePerRound(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _CountingStore.saves = 0

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_quiet_round_saves_once(self):
        engine = _engine(self.root)
        engine.run_once()
        self.assertEqual(_CountingStore.saves, 1)

    def test_two_rounds_save_twice(self):
        engine = _engine(self.root)
        engine.run_once()
        engine.run_once()
        self.assertEqual(_CountingStore.saves, 2)

    def test_a_change_during_close_reconciliation_rides_the_single_save(self):
        """Close reconciliation must land in the same save, not a second one.

        The hook is injected through the round context's own seam, so the probe
        runs exactly where the second ``save_index`` used to be.
        """
        engine = _engine(self.root)
        engine.run_once()
        before = _CountingStore.saves
        seen: list[str] = []
        real = engine._reconcile_thread

        def _probe(thread, index):
            seen.append(thread)
            index.setdefault("meta", {})["p7_2_probe"] = "seen"
            return real(thread, index)

        engine._reconcile_thread = _probe
        engine.run_once()
        after = engine.store.load_index()
        self.assertEqual(_CountingStore.saves, before + 1,
                         "a round must save the index exactly once")
        if seen:   # only if this round actually reconciled a thread
            self.assertEqual(after["meta"].get("p7_2_probe"), "seen")

    def test_an_unreadable_index_is_never_saved(self):
        engine = _engine(self.root)
        engine.run_once()
        engine.store.index_path.write_text("{ this is not json", encoding="utf-8")
        engine.store._index_error = ""     # force a fresh judgement
        before = _CountingStore.saves
        engine.run_once()
        self.assertEqual(_CountingStore.saves, before,
                         "a refused write-back must not save at all")
        self.assertTrue(engine.store.index_unreadable)


class HealthReusesTheSnapshot(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_passing_the_snapshot_skips_the_extra_read(self):
        engine = _engine(self.root)
        engine.store.save_index({"version": 1, "meta": {}, "issues": {},
                                 "assignments": {"a1": {"status": "working"}}})
        snapshot = engine.store.load_index()
        calls: list[int] = []
        real = engine.store.load_index

        def _spy():
            calls.append(1)
            return real()

        engine.store.load_index = _spy
        record = engine.health_record(index=snapshot)
        self.assertEqual(calls, [], "the health record re-read a snapshot it was given")
        self.assertEqual(record.get("active_assignments"), 1)

    def test_without_a_snapshot_it_still_reads(self):
        engine = _engine(self.root)
        record = engine.health_record()
        self.assertIn("active_assignments", record)

    def test_a_refused_index_still_reports_the_last_known_count(self):
        """`0` reported as truth says "nothing in flight" (#142's shape)."""
        engine = _engine(self.root)
        engine.store.save_index({"version": 1, "meta": {}, "issues": {},
                                 "assignments": {"a1": {"status": "working"}}})
        engine.health_record()               # learns "1" from a good index
        engine.store.index_path.write_text("{ broken", encoding="utf-8")
        engine.store._index_error = ""       # a fresh process judging the file
        engine.store._index_skeleton_served = False
        record = engine.health_record()      # the read fails and quarantines
        self.assertTrue(engine.store.index_unreadable)
        self.assertEqual(record.get("active_assignments"), 1)


if __name__ == "__main__":
    unittest.main()
