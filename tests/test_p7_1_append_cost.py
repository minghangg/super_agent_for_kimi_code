"""P7-1: appending N rows costs O(N) reads, and the counter is derived.

The defect this pins down: every append answered "how many data rows does this
segment hold?" by opening the file and parsing every line. Three writers did
that per row, so filling a 10 000-row segment re-read the whole thing once per
row.

What a test can measure cheaply is **the number of times the counting function
runs over a full segment**, not wall-clock time. Each factory wraps
``log_rows.recount`` and counts the *bytes* it scans, which is the quantity the
card is about.

Run: ``python -m pytest tests/test_p7_1_append_cost.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import log_rows, log_rotate, sess_events, session_ledger


class _ScanCounter:
    """Count bytes scanned by ``log_rows.recount`` (the only full-file read)."""

    def __init__(self) -> None:
        self.bytes = 0
        self.calls = 0

    def __call__(self, path):
        path = Path(path)
        self.calls += 1
        try:
            self.bytes += path.stat().st_size
        except OSError:
            pass
        return _real_recount(path)


_real_recount = log_rows.recount


class AppendCost(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_n_appends_scan_about_one_segment_not_n_segments(self):
        path = self.dir / "events.jsonl"
        rows = 200
        for i in range(rows):
            log_rotate.append_bounded(path, {"n": i}, 10_000)

        counter = _ScanCounter()
        with mock.patch.object(log_rows, "recount", counter):
            for i in range(rows):
                log_rotate.append_bounded(path, {"n": rows + i}, 10_000)

        # The metadata is correct, so not one append recounts: zero full scans.
        self.assertEqual(counter.calls, 0, f"scanned {counter.bytes} bytes for {rows} appends")
        self.assertEqual(log_rows.read_count(path), 2 * rows)

    def test_a_missing_counter_recounts_once_then_reuses(self):
        path = self.dir / "events.jsonl"
        for i in range(10):
            log_rotate.append_bounded(path, {"n": i}, 10_000)
        log_rows.counter_path(path).unlink()

        counter = _ScanCounter()
        with mock.patch.object(log_rows, "recount", counter):
            for i in range(10):
                log_rotate.append_bounded(path, {"n": 10 + i}, 10_000)

        self.assertEqual(counter.calls, 1, "one recount after the counter is gone")
        self.assertEqual(log_rows.read_count(path), 20)

    def test_the_counter_is_rebuildable_from_the_file(self):
        path = self.dir / "events.jsonl"
        for i in range(7):
            log_rotate.append_bounded(path, {"n": i}, 10_000)
        log_rows.counter_path(path).unlink()
        self.assertEqual(log_rows.read_count(path), 7)

    def test_a_stale_counter_is_not_trusted(self):
        path = self.dir / "events.jsonl"
        log_rotate.append_bounded(path, {"n": 0}, 10_000)
        log_rows.save_count(path, 1)
        # Somebody appended behind our back: the byte size moved.
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"n": 99}) + "\n")
        self.assertEqual(log_rows.read_count(path), 2)


class MarkersAreNotData(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_the_marker_does_not_shift_the_bound(self):
        """A fresh segment starts with one marker; it must not count as a row."""
        path = self.dir / "events.jsonl"
        limit = 5
        for i in range(limit):
            log_rotate.append_bounded(path, {"n": i}, limit)
        rotated = log_rotate.rotate(path)
        self.assertTrue(rotated["recorded"])
        self.assertEqual(log_rows.read_count(path), 0, "marker counted as data")
        log_rotate.append_bounded(path, {"n": limit}, limit)
        self.assertEqual(log_rows.read_count(path), 1)
        self.assertEqual(len((self.dir / "events.jsonl").read_text(
            encoding="utf-8").splitlines()), 2, "marker + one row")

    def test_rotation_forgets_the_counters_it_moved(self):
        path = self.dir / "events.jsonl"
        log_rotate.append_bounded(path, {"n": 0}, 10)
        self.assertTrue(log_rows.counter_path(path).exists(), "gap: no counter to move")
        log_rotate.rotate(path)
        # The new segment has no counter yet; the moved segment's count went
        # with it instead of describing the file that replaced it.
        self.assertFalse(log_rows.counter_path(path).exists())
        self.assertFalse(log_rows.counter_path(
            path.with_name(path.name + ".1")).exists())


class CrashRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_crash_before_the_count_is_saved_costs_one_recount(self):
        path = self.dir / "events.jsonl"
        for i in range(4):
            log_rotate.append_bounded(path, {"n": i}, 1_000)
        log_rows.counter_path(path).unlink()   # simulate "append landed, count lost"
        self.assertEqual(log_rows.read_count(path), 4)
        log_rotate.append_bounded(path, {"n": 4}, 1_000)
        self.assertEqual(log_rows.read_count(path), 5)


class BothWritersAgree(unittest.TestCase):
    """``session_ledger`` and ``log_rotate`` count the same stream once."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._old = session_ledger.MAX_EVENT_LINES

    def tearDown(self) -> None:
        session_ledger.MAX_EVENT_LINES = self._old
        self._tmp.cleanup()

    def test_interleaved_writes_rotate_at_the_same_boundary(self):
        session_ledger.MAX_EVENT_LINES = 4
        path = self.dir / "events.jsonl"
        cfg = {"logs": {"events_max_lines": 4},
               "engine": {"session_state_dir": str(self.dir)}}

        session_ledger.emit("run.started", cfg=cfg)     # 1
        log_rotate.append_bounded(path, {"n": 1}, 4)    # 2
        session_ledger.emit("run.started", cfg=cfg)     # 3
        log_rotate.append_bounded(path, {"n": 2}, 4)    # 4
        session_ledger.emit("run.started", cfg=cfg)     # 5 -> rotates first

        first = self.dir / "events.jsonl.1"
        self.assertTrue(first.is_file(), "the bound is shared by both writers")
        current = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(current), 2, "marker + the row that triggered it")
        self.assertEqual(log_rows.read_count(path), 1)

    def test_sess_events_uses_the_derived_count(self):
        old = sess_events.MAX_EVENT_LINES
        sess_events.MAX_EVENT_LINES = 3
        try:
            for i in range(3):
                sess_events.emit("session.created", root=self.dir, key="k%d" % i)
            self.assertEqual(log_rows.read_count(self.dir / "events.jsonl"), 3)
        finally:
            sess_events.MAX_EVENT_LINES = old


if __name__ == "__main__":
    unittest.main()
