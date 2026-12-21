"""Public-input tests for the health snapshot assembly, after it moved.

Four pieces moved into :mod:`engine_parts.health_flag`: the record projection,
the snapshot write, the per-round skipped-write row, and the bus fault capture.
The properties a move must not change:

* an unreadable index does **not** overrule the last good ``active_assignments``;
* the bus fault and the checkout version are refreshed on every write, not
  captured once per process;
* a skipped write-back logs one row per round, not one per save site.

Run: ``python -m pytest tests/test_p4_7_health_snapshot.py -q``
"""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent.engine_parts import health_flag as flag


class Store:
    def __init__(self, index=None, index_unreadable=""):
        self._index = index or {"assignments": {}}
        self.index_unreadable = index_unreadable
        self.index_quarantined = ""
        self.events = []
        self.health_path = "health.json"

    def load_index(self):
        return self._index

    def log_event(self, row):
        self.events.append(row)


class Engine:
    """A stand-in for ``Engine``: the facts the projection reads."""

    def __init__(self, *, index=None, index_unreadable="", index_error=""):
        self.store = Store(index, index_unreadable)
        self.mode = "assist"
        self.last_loop_at = None
        self.last_successful_action_at = None
        self.started_at = "2026-12-09T00:00:00+00:00"
        self.code_commit = "abc123"
        self.worktree_dirty = False
        self._index_error = index_error
        self._stream_error = ""
        self._bus_last_error = ""
        self._active_assignments_last = 0
        self._index_skip_logged = False
        self.bus = None


class RecordProjects(unittest.TestCase):
    def test_the_snapshot_carries_the_host_facts(self):
        snap = flag.record(Engine(), pid=4242)
        self.assertEqual(snap["pid"], 4242)
        self.assertEqual(snap["mode"], "assist")
        self.assertEqual(snap["code_commit"], "abc123")
        self.assertEqual(snap["bus_last_error"], "")

    def test_the_round_arguments_reach_the_snapshot(self):
        snap = flag.record(Engine(), pid=1, error="boom", degraded=True,
                           running=False, phase="stopped")
        self.assertEqual(snap["last_error"], "boom")
        self.assertTrue(snap["degraded"])
        self.assertFalse(snap["running"])

    def test_an_unreadable_index_keeps_the_last_good_count(self):
        engine = Engine(index_error="index.json 读不出")
        engine._active_assignments_last = 7
        snap = flag.record(engine, pid=1)
        self.assertEqual(snap["active_assignments"], 7,
                         "0 reported as truth says 'nothing in flight'")

    def test_a_readable_index_refreshes_the_stored_count(self):
        engine = Engine(index={"assignments": {"a": {"status": "working"}}})
        engine._active_assignments_last = 99
        snapshot = flag.record(engine, pid=1)
        self.assertEqual(snapshot["active_assignments"], 1)
        self.assertEqual(engine._active_assignments_last, 1)

    def test_the_stream_fault_is_folded_in(self):
        engine = Engine(index_error="stream gone")
        engine._stream_error = "stream gone"
        self.assertEqual(flag.record(engine, pid=1)["last_error"],
                         "stream gone")


class BusFault:
    """A bus whose healthz raises: the fault must reach the snapshot."""

    def healthz(self):
        raise TimeoutError("bus down")


class WriteRefreshesPerCall(unittest.TestCase):
    def test_the_bus_fault_and_version_are_read_on_every_write(self):
        engine = Engine()
        engine.bus = BusFault()
        calls, written = [], []

        def version():
            calls.append(1)
            return (f"commit{len(calls)}", len(calls) > 1)

        with mock.patch.object(flag.health, "write",
                               side_effect=lambda path, snap: written.append(snap) or snap):
            flag.write_snapshot(engine, pid=1, code_version=version)
            flag.write_snapshot(engine, pid=1, code_version=version)
        self.assertEqual(len(calls), 2, "the version was captured once")
        self.assertEqual(len(written), 2)
        self.assertEqual(written[0]["code_commit"], "commit1")
        self.assertEqual(written[1]["code_commit"], "commit2")
        self.assertTrue(written[1]["worktree_dirty"])
        self.assertIn("bus down", engine._bus_last_error)
        self.assertIn("bus down", written[1]["last_error"])

    def test_the_write_goes_to_the_store_health_path(self):
        engine = Engine()
        seen = {}

        def capture(path, snap):
            seen["path"], seen["snap"] = path, snap
            return snap

        with mock.patch.object(flag.health, "write", side_effect=capture):
            snap = flag.write_snapshot(engine, pid=1,
                                       code_version=lambda: ("c", False))
        self.assertEqual(seen["path"], engine.store.health_path)
        self.assertEqual(snap["pid"], 1)
        self.assertEqual(snap["code_commit"], "c")


class ActionSuccess(unittest.TestCase):
    def test_the_success_timestamp_is_the_snapshots_field(self):
        engine = Engine()
        flag.note_action_success(engine, "T-success")
        self.assertEqual(engine.last_successful_action_at, "T-success")
        self.assertEqual(flag.record(engine, pid=1)["last_successful_action_at"],
                         "T-success")


class BusCapture(unittest.TestCase):
    def test_a_healthy_bus_leaves_no_fault(self):
        engine = Engine()
        flag.capture_bus_error(engine)
        self.assertEqual(engine._bus_last_error, "")

    def test_a_raising_bus_is_recorded_not_raised(self):
        engine = Engine()
        engine.bus = BusFault()
        flag.capture_bus_error(engine)
        self.assertIn("bus down", engine._bus_last_error)


class SkipWriteBack(unittest.TestCase):
    def test_one_row_per_round(self):
        engine = Engine(index_error="index gone")
        flag.skip_write_back(engine, "T1")
        flag.skip_write_back(engine, "T2")
        self.assertEqual(len(engine.store.events), 1)
        row = engine.store.events[0]
        self.assertEqual(row["type"], "index.write_back_skipped")
        self.assertEqual(row["at"], "T1")
        self.assertEqual(row["error"], "index gone")
        self.assertEqual(row["consumers"], ["doctor", "health"])

    def test_a_new_round_logs_again(self):
        engine = Engine()
        flag.skip_write_back(engine, "T1")
        engine._index_skip_logged = False       # begin_round resets the flag
        flag.skip_write_back(engine, "T2")
        self.assertEqual(len(engine.store.events), 2)


if __name__ == "__main__":
    unittest.main()
