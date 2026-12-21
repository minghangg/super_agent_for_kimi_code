"""``Store.reload_verified``: the explicit exit from the #213 skeleton latch.

``load_index`` latches the skeleton for the life of the process, so a restored
file cannot unlock the write by being read again - that is deliberate, because
the skeleton in memory predates the file. A person who restored the file needs
one explicit, strict re-verification instead. It is strict in both directions:

* it succeeds only on a real, readable, object-shaped index, and only then
  clears the fault and the latch;
* a still-locked file, a missing file beside a kept ``.corrupt.*`` copy, and a
  non-object top level all raise :class:`IndexRefused`, leave the main file
  untouched and leave both latches set.

The success is recorded in ``events.jsonl`` as ``index.reloaded_verified`` with
the earlier fault and the kept copy names - history, not configuration.

Run: ``python -m pytest tests/test_index_reload_verified.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent.store import IndexRefused, Store

GOOD = {
    "version": 1,
    "meta": {"run_count": 40502},
    "issues": {},
    "assignments": {f"asg_{n}": {"status": "done"} for n in range(338)},
}

EVENT_KEYS = {"type", "at", "previous_error", "quarantined", "assignments"}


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

    def lock(self, store: Store) -> None:
        """Make the next reads raise ``PermissionError``, then read once."""
        original = Path.read_text
        try:
            Path.read_text = lambda p, encoding: (_ for _ in ()).throw(
                PermissionError(13, "denied", str(p)))
            store.load_index()
        finally:
            Path.read_text = original

    def events(self) -> list[dict]:
        path = self.root / "events.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def kept(self) -> list[str]:
        return sorted(p.name for p in self.root.glob("index.json.corrupt.*"))


class SuccessClearsTheLatch(Base):
    def test_a_restored_file_verifies_and_reopens_the_write(self):
        store = self.store()
        self.lock(store)
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)

        index = store.reload_verified()
        self.assertEqual(len(index["assignments"]), 338, "the real file, not a skeleton")
        self.assertEqual(store.index_unreadable, "")
        self.assertTrue(store.index_writable)

    def test_a_plain_load_does_not_clear_the_latch(self):
        store = self.store()
        self.lock(store)
        again = store.load_index()
        self.assertEqual(len(again["assignments"]), 338, "the read sees the file")
        self.assertTrue(store.index_unreadable, "the fault stays named")
        self.assertFalse(store.index_writable, "only reload_verified reopens it")

    def test_the_verified_snapshot_has_the_default_keys(self):
        store = self.store()
        self.path.write_text("{}", encoding="utf-8")
        index = store.reload_verified()
        self.assertEqual(sorted(index),
                         ["assignments", "issues", "meta", "version"])

    def test_the_reload_is_recorded_with_the_fault_and_the_kept_name(self):
        store = self.store()
        broken = '{"assignments": '
        self.path.write_text(broken, encoding="utf-8")
        store.load_index()
        kept = store.index_quarantined
        self.assertTrue(kept.startswith("index.json.corrupt."))

        self.path.write_text(json.dumps(GOOD), encoding="utf-8")
        store.reload_verified()

        events = [e for e in self.events() if e.get("type") == "index.reloaded_verified"]
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(set(event), EVENT_KEYS, "no configuration or credentials")
        self.assertIn("JSONDecodeError", event["previous_error"])
        self.assertIn(kept, event["quarantined"])
        self.assertEqual(event["assignments"], 338)


class SaveAfterReloadKeepsTheData(Base):
    def test_assignments_do_not_shrink_and_run_count_continues(self):
        store = self.store()
        self.lock(store)
        index = store.reload_verified()
        store.save_index(index)

        after = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(after["assignments"]), 338)
        self.assertEqual(after["meta"]["run_count"], 40502)
        self.assertEqual(store.index_quarantined, "")


class RefusalsLeaveEverythingAsItWas(Base):
    def test_still_locked_refuses_without_writing_or_unlocking(self):
        store = self.store()
        self.lock(store)
        before = self.path.read_bytes()
        original = Path.read_text
        try:
            Path.read_text = lambda p, encoding: (_ for _ in ()).throw(
                PermissionError(13, "denied", str(p)))
            with self.assertRaises(IndexRefused):
                store.reload_verified()
        finally:
            Path.read_text = original
        self.assertEqual(self.path.read_bytes(), before, "the bytes are the only copy")
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)
        self.assertEqual(self.kept(), [])
        self.assertNotIn("index.reloaded_verified",
                         [e.get("type") for e in self.events()])

    def test_missing_beside_a_kept_copy_refuses(self):
        store = self.store()
        self.path.write_text('{"assignments": ', encoding="utf-8")
        store.load_index()
        self.assertEqual(len(self.kept()), 1)
        self.path.unlink(missing_ok=True)

        with self.assertRaises(IndexRefused):
            store.reload_verified()
        self.assertFalse(self.path.is_file(), "no skeleton written over the loss")
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)
        self.assertEqual(len(self.kept()), 1)

    def test_non_object_top_level_refuses(self):
        store = self.store()
        self.lock(store)
        self.path.write_text("[1, 2, 3]", encoding="utf-8")

        with self.assertRaises(IndexRefused):
            store.reload_verified()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "[1, 2, 3]")
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)
        self.assertEqual(self.kept(), [], "a refusal does not quarantine")

    def test_accept_empty_index_does_not_make_it_succeed(self):
        store = self.store(accept_empty_index=True)
        self.lock(store)
        original = Path.read_text
        try:
            Path.read_text = lambda p, encoding: (_ for _ in ()).throw(
                PermissionError(13, "denied", str(p)))
            with self.assertRaises(IndexRefused):
                store.reload_verified()
        finally:
            Path.read_text = original
        self.assertTrue(store.index_unreadable, "the flag is not a verification")
        self.assertNotIn("index.reloaded_verified",
                         [e.get("type") for e in self.events()])


class AVanishedFileAfterAFaultIsNotAFreshRoot(Base):
    """A missing file is history loss once this process already named a fault."""

    def test_missing_after_a_lock_refuses(self):
        store = self.store()
        self.lock(store)
        self.path.unlink(missing_ok=True)
        self.assertEqual(self.kept(), [], "the lock never quarantined")

        with self.assertRaises(IndexRefused):
            store.reload_verified()
        self.assertFalse(self.path.is_file(), "no skeleton written over the loss")
        self.assertTrue(store.index_unreadable, "the fault stays named")
        self.assertFalse(store.index_writable)
        self.assertNotIn("index.reloaded_verified",
                         [e.get("type") for e in self.events()])

    def test_missing_after_a_quarantine_refuses_even_without_the_kept_copy(self):
        store = self.store()
        self.path.write_text('{"assignments": ', encoding="utf-8")
        store.load_index()
        kept = self.kept()
        self.assertEqual(len(kept), 1)
        (self.root / kept[0]).unlink()

        with self.assertRaises(IndexRefused):
            store.reload_verified()
        self.assertFalse(self.path.is_file())
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)

    def test_a_genuine_fresh_root_still_verifies(self):
        self.path.unlink()
        store = self.store()
        index = store.reload_verified()
        self.assertEqual(index["assignments"], {})
        self.assertTrue(store.index_writable)
        self.assertIn("index.reloaded_verified",
                      [e.get("type") for e in self.events()])


class AFailedEventLeavesTheStoreRefused(Base):
    """The success event lands before the latch clears: no halfway-ready store."""

    def test_a_failing_append_keeps_the_latches(self):
        store = self.store()
        self.lock(store)
        before = self.path.read_bytes()

        def boom(_event):
            raise OSError(28, "No space left on device", str(store.events_path))

        store.log_event = boom
        with self.assertRaises(OSError):
            store.reload_verified()

        self.assertEqual(self.path.read_bytes(), before, "the main file is untouched")
        self.assertTrue(store.index_unreadable, "the fault stays named")
        self.assertFalse(store.index_writable, "a failed record must not unlock")
        self.assertNotIn("index.reloaded_verified",
                         [e.get("type") for e in self.events()])

    def test_a_failing_append_after_a_quarantine_keeps_the_latch(self):
        store = self.store()
        self.path.write_text('{"assignments": ', encoding="utf-8")
        store.load_index()
        self.path.write_text(json.dumps(GOOD), encoding="utf-8")

        def boom(_event):
            raise OSError(5, "I/O error", str(store.events_path))

        store.log_event = boom
        with self.assertRaises(OSError):
            store.reload_verified()
        self.assertTrue(store.index_unreadable)
        self.assertFalse(store.index_writable)
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))
                             ["assignments"]), 338)


if __name__ == "__main__":
    unittest.main()
