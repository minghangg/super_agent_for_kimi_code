"""``index.json`` faults: a lock is not a loss, and a skeleton never wins (#213).

The production incident this pins, in order:

1. another process held ``index.json`` open, so a read raised
   ``PermissionError`` - **not** a broken file;
2. #78's guard moved it aside and deleted the main file;
3. a person restored the 338-assignment copy by hand;
4. the restart loaded it, but the same process had already built its empty
   skeleton *before* the restore, so the round wrote that skeleton back -
   338 rows compiled into 1.

Both halves are asserted separately here: a transient fault must leave the
bytes alone (1-2), and a process that served the skeleton must never write back
even after the file became readable (4).

Run: ``python -m pytest tests/test_iss213_index_guard.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import index_guard
from super_agent.store import IndexRefused, Store

GOOD = {
    "version": 1,
    "meta": {"run_count": 40502},
    "issues": {},
    "assignments": {f"asg_{n}": {"status": "done"} for n in range(338)},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "index.json"
        self.path.write_text(json.dumps(GOOD), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def store(self, **kw) -> Store:
        return Store(self.root, **kw)

    def kept(self) -> list[str]:
        return sorted(p.name for p in self.root.glob("index.json.corrupt.*"))


class TransientIsNotCorruption(Base):
    """Judgement 1: a locked file keeps its bytes and produces no kept copy."""

    def test_oserror_is_classified_transient(self):
        self.assertEqual(index_guard.classify(OSError("in use")),
                         index_guard.TRANSIENT)
        self.assertEqual(index_guard.classify(PermissionError(13, "denied")),
                         index_guard.TRANSIENT)
        self.assertEqual(index_guard.classify(FileNotFoundError()),
                         index_guard.MISSING)
        self.assertEqual(index_guard.classify(json.JSONDecodeError("x", "", 0)),
                         index_guard.CORRUPT)

    def test_read_retries_a_transient_fault_then_gives_up(self):
        calls = []

        def flaky(path, encoding):
            calls.append(1)
            raise PermissionError(13, "denied", str(path))

        original = Path.read_text
        slept = []
        try:
            Path.read_text = flaky
            data, kind, error = index_guard.read(
                self.path, attempts=3, delay_s=0.01, sleep=slept.append)
        finally:
            Path.read_text = original
        self.assertIsNone(data)
        self.assertEqual(kind, index_guard.TRANSIENT)
        self.assertEqual(len(calls), 3, "attempts are bounded, not a loop")
        self.assertEqual(len(slept), 2, "one gap fewer than attempts")
        self.assertIn("PermissionError", error)

    def test_read_succeeds_on_a_later_attempt(self):
        original = Path.read_text
        attempts = []

        def second_try(path, encoding):
            attempts.append(1)
            if len(attempts) == 1:
                raise PermissionError(13, "denied", str(path))
            return original(path, encoding)

        try:
            Path.read_text = second_try
            data, kind, _error = index_guard.read(
                self.path, attempts=3, delay_s=0.0, sleep=lambda _s: None)
        finally:
            Path.read_text = original
        self.assertEqual(kind, "")
        self.assertEqual(len(data["assignments"]), 338, "the real file, not a skeleton")

    def test_a_transient_fault_never_quarantines(self):
        store = self.store()
        original = Path.read_text

        def denied(path, encoding):
            raise PermissionError(13, "denied", str(path))

        try:
            Path.read_text = denied
            data = store.load_index()
        finally:
            Path.read_text = original
        self.assertEqual(data["assignments"], {})
        self.assertTrue(self.path.is_file(), "the bytes are the only copy")
        self.assertEqual(self.kept(), [], "a lock is not a corruption")
        self.assertTrue(store.index_unreadable)
        self.assertIn("PermissionError", store.index_unreadable)


class CorruptionStillQuarantines(Base):
    """Judgement 2: #78's behaviour is unchanged for a real broken file."""

    def test_bad_json_still_moves_the_file_aside(self):
        # Damaged after construction on purpose: ``check_migration`` refuses a
        # broken file at startup, so a fixture that writes it first would never
        # reach the code under test (same shape as ``test_index_unreadable``).
        store = self.store()
        broken = '{"version": 1, "assignments": {'
        self.path.write_text(broken, encoding="utf-8")
        store.load_index()
        self.assertEqual(len(self.kept()), 1)
        self.assertEqual((self.root / self.kept()[0]).read_text(encoding="utf-8"),
                         broken, "the damaged bytes are kept, not repaired")
        self.assertFalse(store.index_writable)


class RestoreNeverLoadsOntoAServedSkeleton(Base):
    """Judgement 4: the #213 defect B - a late read must not unlock the write."""

    def test_a_restored_file_after_the_skeleton_still_refuses(self):
        store = self.store()
        broken = '{"assignments": '
        self.path.write_text(broken, encoding="utf-8")
        served = store.load_index()
        self.assertEqual(served["assignments"], {}, "the round got a skeleton")

        self.path.write_text(json.dumps(GOOD), encoding="utf-8")   # restored
        reloaded = store.load_index()
        self.assertEqual(len(reloaded["assignments"]), 338, "the read sees the restore")

        self.assertFalse(store.index_writable,
                         "the skeleton in memory predates this file")
        with self.assertRaises(IndexRefused):
            store.save_index(reloaded)
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))
                             ["assignments"]), 338, "the restored file is intact")

    def test_a_late_read_does_not_clear_the_fault(self):
        store = self.store()
        original = Path.read_text
        try:
            Path.read_text = lambda p, encoding: (_ for _ in ()).throw(
                PermissionError(13, "denied", str(p)))
            store.load_index()
        finally:
            Path.read_text = original
        store.load_index()
        self.assertTrue(store.index_unreadable, "the fault stays named")
        self.assertFalse(store.index_writable)

    def test_accepting_the_loss_still_rebuilds(self):
        store = self.store()
        self.path.write_text('{"assignments": ', encoding="utf-8")
        store.load_index()
        store.accept_empty_index()
        store.save_index({"version": 1, "meta": {}, "issues": {}, "assignments": {}})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))
                         ["assignments"], {})


class FreshRootIsStillAllowed(Base):
    """Judgement 5: a genuinely first start writes its empty index."""

    def test_missing_file_and_no_kept_copy_is_a_fresh_root(self):
        self.path.unlink()
        store = self.store()
        self.assertEqual(store.load_index()["assignments"], {})
        self.assertEqual(store.index_problem(), "")
        store.save_index({"version": 1, "meta": {}, "issues": {}, "assignments": {}})
        self.assertTrue(self.path.is_file(), "the skeleton is the new index")
        self.assertEqual(self.kept(), [])

    def test_a_missing_file_beside_a_kept_copy_is_refused(self):
        self.path.unlink()
        (self.root / "index.json.corrupt.20260101-000000-000000").write_text(
            "{}", encoding="utf-8")
        store = self.store()
        store.load_index()
        self.assertIn("index.json is missing", store.index_problem())
        self.assertFalse(store.index_writable)


class HealthyIndexRoundTrips(Base):
    """Judgement 3: an existing good index is loaded, never rebuilt."""

    def test_run_count_and_assignments_survive_a_save(self):
        store = self.store()
        index = store.load_index()
        self.assertEqual(len(index["assignments"]), 338)
        store.save_index(index)
        after = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(after["meta"]["run_count"], 40502)
        self.assertEqual(len(after["assignments"]), 338)
        self.assertEqual(store.index_quarantined, "")


class SkeletonHasOneDefinition(unittest.TestCase):
    def test_skeleton_key_set(self):
        self.assertEqual(sorted(index_guard.skeleton()),
                         ["assignments", "issues", "meta", "version"])


if __name__ == "__main__":
    unittest.main()
