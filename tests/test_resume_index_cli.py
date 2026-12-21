"""``resume-index``: the CLI entry to ``Store.reload_verified`` (#213).

What the command must guarantee, each pinned by a test below:

* the engine lock comes first - a held lock is exit 4, names ``engine.pid``,
  and nothing is written;
* a restored file verifies: exit 0, 338 assignments and ``meta.run_count``
  reported;
* a file that still cannot be read is exit 5 and the main file is unchanged;
* a file that vanished after a recorded fault is refused (loss of history, not
  a fresh root);
* a failed event append leaves the store refused (``reload_verified`` writes
  the event before it clears the latches);
* the lock is released on success and on refusal.

Run: ``python -m pytest tests/test_resume_index_cli.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import cli_resume_index
from super_agent.cli_parser import build_parser
from super_agent.pidlock import PidLock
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

    def cli(self) -> tuple[int, str, str]:
        args = build_parser().parse_args(["resume-index", "--state-dir", str(self.root)])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = args.func(args)
        return rc, out.getvalue(), err.getvalue()

    def lock_reads(self, store: Store) -> None:
        """Make the next read raise ``PermissionError``, then read once."""
        original = Path.read_text
        try:
            Path.read_text = lambda p, encoding: (_ for _ in ()).throw(
                PermissionError(13, "denied", str(p)))
            store.load_index()
        finally:
            Path.read_text = original

    def kept(self) -> list[str]:
        return sorted(p.name for p in self.root.glob("index.json.corrupt.*"))


class TheLockComesFirst(Base):
    def test_a_held_lock_is_exit_4_and_writes_nothing(self):
        holder = PidLock(self.root / "engine.pid", argv=["super_agent", "run"])
        acquired, _info = holder.try_acquire()
        self.assertTrue(acquired)
        try:
            before = self.path.read_bytes()
            rc, out, err = self.cli()
        finally:
            holder.release()
        self.assertEqual(rc, 4)
        self.assertIn("engine.pid", err)
        self.assertEqual(out, "", "no success line on a refusal")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.root / "events.jsonl").is_file(),
                         "no engine, no event")


class AVerifiedFile(Base):
    def test_the_restored_index_reports_338_and_run_count(self):
        rc, out, err = self.cli()
        self.assertEqual(rc, 0, err)
        self.assertIn("assignments=338", out)
        self.assertIn("run_count=40502", out)

    def test_the_lock_is_released_after_success(self):
        rc, _out, err = self.cli()
        self.assertEqual(rc, 0, err)
        self.assertFalse((self.root / "engine.pid").exists())


class StillUnreadable(Base):
    def test_a_corrupt_file_is_exit_5_and_untouched(self):
        broken = b'{"assignments": '
        self.path.write_bytes(broken)
        rc, _out, err = self.cli()
        self.assertEqual(rc, 5, err)
        self.assertEqual(self.path.read_bytes(), broken, "the main file is not written")
        self.assertFalse((self.root / "engine.pid").exists(), "the lock is released")

    def test_a_non_object_top_level_is_exit_5_and_untouched(self):
        self.path.write_text("[]", encoding="utf-8")
        rc, _out, err = self.cli()
        self.assertEqual(rc, 5, err)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "[]")


class VanishedAfterFault(Base):
    def test_a_missing_file_after_a_fault_is_refused(self):
        store = Store(self.root)
        self.lock_reads(store)
        self.assertTrue(store.index_unreadable)
        self.path.unlink()

        with self.assertRaises(IndexRefused):
            store.reload_verified()
        self.assertFalse(self.path.exists(), "the absence is not filled in")
        self.assertFalse(store.index_writable)


class EventFailureKeepsTheStoreRefused(Base):
    def test_a_failed_event_append_leaves_both_latches_set(self):
        store = Store(self.root)
        self.lock_reads(store)
        with mock.patch.object(Store, "log_event",
                               side_effect=OSError(28, "disk full")):
            with self.assertRaises(OSError):
                store.reload_verified()
        self.assertTrue(store.index_unreadable, "the fault is still named")
        self.assertFalse(store.index_writable, "the write stays refused")

    def test_the_cli_reports_5_when_the_event_cannot_be_written(self):
        before = self.path.read_bytes()
        with mock.patch.object(Store, "log_event",
                               side_effect=OSError(28, "disk full")):
            rc, _out, err = self.cli()
        self.assertEqual(rc, 5, err)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.root / "engine.pid").exists(), "the lock is released")


if __name__ == "__main__":
    unittest.main()
