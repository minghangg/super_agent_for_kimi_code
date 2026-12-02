"""#172: the two ledger-split corners #160 left behind.

Item 1 -- taking the lock was outside the ``try``
-------------------------------------------------
``ledger_split.append`` opened the lock file and spun on it **before** any
handler, so its two failures escaped the one type the callers handle:
``open()`` on a path a directory occupies raised ``PermissionError``, and a
held lock raised ``LedgerLockError`` -- which nothing caught at all. Both
surfaced as a traceback after ``issue_cli`` had already posted the comment,
the exact symptom :mod:`super_agent.ledger_lock` exists to prevent. Both cases
here drive a **real** failure (a directory in the lock file's place; a lock
actually held) and assert the named refusal reaches the top.

Item 2 -- an unterminated last line swallowed the window's rows
---------------------------------------------------------------
``ledger_swap`` appends bytes, so when the live file's last row had no ``\\n``
a row arriving mid-window was glued onto it: two good rows became one
unparsable line, in the archive as well. ``swap`` now terminates the last line
**in the archive** and reports it; the live file is not pre-written, so a
refused swap still leaves it byte-identical.

Run: ``python -m pytest tests/test_iss172_ledger_edges.py -q``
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

from super_agent import ledger_lock, ledger_split, ledger_swap, session_ledger


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


class Bench(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed(self, count: int = 3, *, terminate_last: bool = True) -> Path:
        for index in range(count):
            ledger_split.append(self.root, {"t": f"2026-01-0{index + 1}T00:00:00",
                                            "i": index}, split="monthly")
        return ledger_split.active_path(self.root)


# ------------------------------------------------------------------ 判据 项 1
class TakingTheLockFailsLoudly(Bench):
    """A lock that cannot be taken is a refused write, named as one."""

    def test_a_lock_path_a_directory_occupies_is_a_named_refusal(self):
        (self.root / ledger_lock.LOCK_NAME).mkdir()
        with self.assertRaises(ledger_split.LedgerSplitError) as caught:
            ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"}, split="monthly")
        message = str(caught.exception)
        self.assertIn("台账写锁文件打不开", message)
        self.assertIn("本次未写入", message)
        self.assertFalse((self.root / ledger_split.LEDGER_NAME).exists(),
                         "取锁失败不得写下任何一行")

    def test_a_held_lock_times_out_as_a_named_refusal(self):
        """Real contention: this process already holds the lock file.

        ``timeout`` is narrowed through the class so the case costs ~0.2s
        instead of the production 15s; the spin and the failure path are the
        real ones. The holder is released before ``tearDown`` -- Windows will
        not remove a directory that still holds an open handle.
        """
        held = ledger_lock.LedgerLock(self.root / ledger_lock.LOCK_NAME)
        held.__enter__()
        real_cls = ledger_lock.LedgerLock

        def short_timeout(path):
            return real_cls(path, timeout=0.2)

        try:
            with (mock.patch.object(ledger_lock, "LedgerLock", short_timeout),
                  self.assertRaises(ledger_split.LedgerSplitError) as caught):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                    split="monthly")
        finally:
            held.__exit__()
        self.assertIn("台账写锁", str(caught.exception))
        self.assertFalse((self.root / ledger_split.LEDGER_NAME).exists())

    def test_the_lock_wraps_its_own_open_failure(self):
        """``LedgerLock`` itself: no bare ``PermissionError`` leaves ``__enter__``."""
        path = self.root / "blocked.lock"
        path.mkdir()
        with self.assertRaises(ledger_lock.LedgerLockError):
            ledger_lock.LedgerLock(path).__enter__()

    def test_session_ledger_turns_the_lock_refusal_into_its_own_type(self):
        """``issue_cli`` only catches ``SessionLedgerError``."""
        (self.root / ledger_lock.LOCK_NAME).mkdir()
        cfg = {"engine": {"session_state_dir": str(self.root)}}
        with self.assertRaises(session_ledger.SessionLedgerError) as caught:
            session_ledger.ledger({"role": "worker"}, cfg=cfg)
        self.assertIn("台账写入失败", str(caught.exception))

    def test_the_gate_reports_and_still_decides(self):
        """The ctx gate's trail must never change a decision."""
        from super_agent import ctx_gate

        (self.root / ledger_lock.LOCK_NAME).mkdir()
        with mock.patch("sys.stderr") as err:
            ctx_gate._ledger({"role": "pm"}, self.root / ledger_split.LEDGER_NAME)
        printed = "".join(str(call.args[0]) for call in err.write.call_args_list
                          if call.args)
        self.assertIn("不阻断", printed)


# ------------------------------------------------------------------ 判据 项 2
class UnterminatedLastLine(Bench):
    """A hand-edited file without a trailing newline must not gain a glued row."""

    def _unterminated(self) -> Path:
        live = self._seed(2)
        with open(live, "a", encoding="utf-8") as fh:
            fh.write('{"t":"2026-01-03T00:00:00","i":"TAIL"}')   # no "\n"
        return live

    def _append_mid_window(self, live: Path, row: dict) -> None:
        real = Path.read_bytes
        state = {"fired": False}

        def patched(path):
            data = real(path)
            if path == live and not state["fired"]:
                state["fired"] = True
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row) + "\n")
            return data

        Path.read_bytes = patched
        self.addCleanup(setattr, Path, "read_bytes", real)

    def test_the_window_row_is_not_glued_onto_the_last_line(self):
        live = self._unterminated()
        self._append_mid_window(live, {"t": "2026-01-20T00:00:00", "i": "WIN"})
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00",
                                                 "i": "feb"}, split="monthly")
        self.assertTrue(result["newline_added"], "补换行必须回传给调用方")
        archived = self.root / result["archived_to"]
        parsed = _rows(archived)
        self.assertEqual([row.get("i") for row in parsed], [0, 1, "TAIL", "WIN"],
                         "归档里每行都必须独立可解析，没有拼行")

    def test_no_row_is_lost_across_the_family(self):
        live = self._unterminated()
        self._append_mid_window(live, {"t": "2026-01-21T00:00:00", "i": "WIN"})
        ledger_split.append(self.root, {"t": "2026-02-01T00:00:00", "i": "feb"},
                            split="monthly")
        rows = [row.get("i") for row in ledger_split.read_rows(self.root)[0]]
        self.assertEqual(rows, [0, 1, "TAIL", "WIN", "feb"])

    def test_a_terminated_file_reports_no_completion(self):
        self._seed(2)
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                     split="monthly")
        self.assertFalse(result["newline_added"])

    def test_a_refused_swap_leaves_the_live_file_byte_identical(self):
        """The terminator goes to the archive, never onto the live file."""
        live = self._unterminated()
        before = live.read_bytes()
        real = Path.write_bytes

        def short_write(path, data):
            real(path, data[:4])

        with (mock.patch.object(Path, "write_bytes", short_write),
              self.assertRaises(ledger_split.LedgerSplitError)):
            ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                split="monthly")
        self.assertEqual(live.read_bytes(), before)

    def test_swap_reports_the_completion_without_rewriting_live(self):
        live = self._unterminated()
        before = live.read_bytes()
        target = self.root / "ledger-2026-01-manual.jsonl"
        report = ledger_swap.swap(live, target)
        self.assertEqual(report, {"newline_added": True})
        self.assertEqual(target.read_bytes(), before + b"\n",
                         "归档 = 原字节 + 一个换行，不多不少")
        self.assertEqual(live.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
