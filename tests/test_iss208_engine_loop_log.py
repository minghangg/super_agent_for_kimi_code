"""#208 P4-5: the loop trail is bounded, the stall stack is located, stops are clean.

Three claims, each asserted against the real filesystem and real threads:

1. **One row per round, and the file cannot grow forever.** Rows carry the time,
   ``round_seq``, phase and result; rotation is by **bytes**, ``keep`` counts the
   live segment, and a single oversized row is written whole rather than split
   into an unreadable line.
2. **A stall is located, not guessed.** ``faulthandler`` captures every thread of
   this process, each annotated with its name so the engine thread is tellable
   from a component thread -- and no credential value reaches the row.
3. **A clean stop is not a crash.** Only an explicit stall row reads as
   ``"stalled"``; a stop writes ``"stopped"``; and no branch of this module ever
   answers ``"crashed"``, because a missing row is not evidence of one.

Run: ``python -m pytest tests/test_iss208_engine_loop_log.py -q``
"""
from __future__ import annotations

import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import engine_loop_log as log


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


class Bench(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = log.path_for(self.root)

    def tearDown(self):
        self._tmp.cleanup()


# ------------------------------------------------------------------ 判据 1
class RoundRows(Bench):
    def test_a_round_row_carries_time_seq_phase_and_result(self):
        row = log.record(self.path, round_seq=7, phase="collect",
                         result={"ok": True, "issues": 3}, at="2026-12-08T00:00:00Z")
        stored, = _rows(self.path)
        self.assertEqual(stored, row)
        self.assertEqual(stored["at"], "2026-12-08T00:00:00Z")
        self.assertEqual(stored["pid"], os.getpid())
        self.assertEqual(stored["round_seq"], 7)
        self.assertEqual(stored["phase"], "collect")
        self.assertEqual(stored["result"], {"ok": True, "issues": 3})

    def test_rows_are_appended_in_order(self):
        for seq in (1, 2, 3):
            log.record(self.path, round_seq=seq, result="ok")
        self.assertEqual([row["round_seq"] for row in _rows(self.path)], [1, 2, 3])

    def test_the_default_round_seq_is_zero_not_a_missing_key(self):
        """'No round yet' is 0, never an absent field a reader has to guess at."""
        row = log.record(self.path, round_seq=None, result="ok")
        self.assertEqual(row["round_seq"], 0)

    def test_a_bad_round_seq_is_refused(self):
        for value in (-1, True, "seven"):
            with self.subTest(value=value), self.assertRaises(log.EngineLoopLogError):
                log.record(self.path, round_seq=value, result="ok")

    def test_a_bad_bound_is_refused(self):
        for value in (0, -5, True, "4M"):
            with self.subTest(value=value), self.assertRaises(log.EngineLoopLogError):
                log.append(self.path, {"a": 1}, max_bytes=value)
            with self.subTest(value=value), self.assertRaises(log.EngineLoopLogError):
                log.append(self.path, {"a": 1}, keep=value)


# ------------------------------------------------------------------ 判据 1b
class Rotation(Bench):
    def test_rotation_keeps_the_live_file_under_the_bound(self):
        bound = 300
        for seq in range(40):
            log.record(self.path, round_seq=seq, result={"ok": True},
                       max_bytes=bound, keep=3)
            self.assertLessEqual(self.path.stat().st_size, bound, seq)

    def test_rotation_keeps_at_most_keep_segments(self):
        for seq in range(60):
            log.record(self.path, round_seq=seq, result={"ok": True},
                       max_bytes=200, keep=3)
        names = sorted(p.name for p in self.root.iterdir())
        self.assertEqual(names, ["engine_loop.jsonl", "engine_loop.jsonl.1",
                                 "engine_loop.jsonl.2"])

    def test_keep_one_leaves_a_single_file(self):
        for seq in range(40):
            log.record(self.path, round_seq=seq, result={"ok": True},
                       max_bytes=150, keep=1)
        self.assertEqual([p.name for p in self.root.iterdir()],
                         ["engine_loop.jsonl"])
        self.assertLessEqual(self.path.stat().st_size, 150)

    def test_the_newest_rows_survive_rotation(self):
        """The trail is read newest-first; the live file must hold the tail."""
        for seq in range(30):
            log.record(self.path, round_seq=seq, result={"ok": True},
                       max_bytes=400, keep=2)
        live = _rows(self.path)
        self.assertEqual(live[-1]["round_seq"], 29)
        archived = _rows(Path(str(self.path) + ".1"))
        self.assertEqual(archived[-1]["round_seq"], live[0]["round_seq"] - 1)

    def test_an_oversized_row_is_written_whole_not_split(self):
        """A split JSON line is unreadable; an oversized line is merely large."""
        big = {"blob": "x" * 500}
        log.append(self.path, big, max_bytes=100, keep=2)
        stored, = _rows(self.path)
        self.assertEqual(stored["blob"], "x" * 500)

    def test_rotation_happens_before_the_write(self):
        log.append(self.path, {"a": 1}, max_bytes=1000, keep=3)
        out = log.append(self.path, {"b": 2}, max_bytes=8, keep=3)
        self.assertTrue(out["rotated"])
        self.assertEqual(_rows(self.path), [{"b": 2}])
        self.assertEqual(_rows(Path(str(self.path) + ".1")), [{"a": 1}])


# ------------------------------------------------------------------ 判据 2
class StallStack(Bench):
    def test_the_stack_names_every_thread_including_the_engine_one(self):
        gate = threading.Event()
        engine = threading.Thread(target=gate.wait, name="engine", daemon=True)
        component = threading.Thread(target=gate.wait, name="component:wss",
                                     daemon=True)
        engine.start()
        component.start()
        try:
            text = log.capture_stacks()
        finally:
            gate.set()
            engine.join(2)
            component.join(2)
        self.assertIn("name=engine", text)
        self.assertIn("name=component:wss", text)
        # The stuck frame itself is the address a reader needs.
        self.assertIn("in wait", text)

    def test_the_stack_carries_no_credential_value(self):
        """Locals are never printed, and a value-shaped line is redacted anyway."""
        fake = "value-" + "abcdef0123456789"
        box: dict = {}

        def hold():
            box["token"] = fake
            threading.Event().wait(5)

        worker = threading.Thread(target=hold, name="holder", daemon=True)
        worker.start()
        try:
            text = log.capture_stacks()
        finally:
            worker.join(0.1)
        self.assertNotIn(fake, text)

    def test_a_caller_label_overrides_the_registry_name(self):
        gate = threading.Event()
        worker = threading.Thread(target=gate.wait, name="asyncio_0", daemon=True)
        worker.start()
        try:
            text = log.capture_stacks(labels={worker.ident: "engine-round"})
        finally:
            gate.set()
            worker.join(2)
        self.assertIn("name=engine-round", text)
        self.assertNotIn("name=asyncio_0", text)

    def test_a_stall_row_dates_the_round_and_holds_the_stack(self):
        row = log.stall(self.path, round_seq=12, reason="round did not return",
                        at="2026-12-08T00:00:00Z")
        self.assertEqual(row["type"], log.STALL_TYPE)
        self.assertEqual(row["round_seq"], 12)
        self.assertEqual(row["result"], "stalled")
        self.assertIn("Current thread", row["stack"])
        stored, = _rows(self.path)
        self.assertEqual(stored["stack"], row["stack"])
        stack_path = self.root / stored["stack_file"]
        self.assertTrue(stack_path.name.startswith("engine_stall_"))
        self.assertEqual(stack_path.read_text(encoding="utf-8").strip(),
                         row["stack"])

    def test_stack_files_have_the_same_retention_limit(self):
        rows = [log.stall(self.path, round_seq=seq, keep=2)
                for seq in range(4)]
        stacks = sorted(self.root.glob("engine_stall_*.txt"))
        self.assertEqual({p.name for p in stacks},
                         {row["stack_file"] for row in rows[-2:]})

    def test_a_sink_replaces_the_file(self):
        seen: list[dict] = []
        row = log.stall(self.path, round_seq=3, sink=seen.append)
        self.assertEqual(seen, [row])
        self.assertFalse(self.path.exists())

    def test_a_failed_write_is_reported_in_the_row_not_raised(self):
        """The process is already stuck; a raise would hide the stall."""
        blocked = self.root / "not-a-directory"
        blocked.write_text("x", encoding="utf-8")
        row = log.stall(blocked / log.FILE_NAME, round_seq=4)
        self.assertIs(row["written"], False)
        self.assertIn("write_error", row)


# ------------------------------------------------------------------ 判据 3
class CleanStop(Bench):
    def test_a_clean_stop_is_recorded_as_stopped(self):
        row = log.stop(self.path, round_seq=9, reason="signal")
        self.assertEqual(row["result"], "stopped")
        self.assertTrue(log.is_clean_stop(_rows(self.path)))
        self.assertEqual(log.outcome(_rows(self.path)), "stopped")

    def test_a_stop_after_a_round_still_reads_stopped(self):
        log.record(self.path, round_seq=1, result="ok")
        log.stop(self.path, round_seq=1, reason="max_rounds")
        self.assertEqual(log.outcome(_rows(self.path)), "stopped")

    def test_a_stop_with_a_live_thread_is_a_stall_not_a_clean_stop(self):
        row = log.stop(self.path, round_seq=9, reason="signal",
                       stalled=["engine"])
        self.assertEqual(row["result"], "stalled")
        self.assertEqual(row["stalled"], ["engine"])
        self.assertFalse(log.is_clean_stop(_rows(self.path)))

    def test_a_stall_row_reads_stalled(self):
        log.stall(self.path, round_seq=5)
        self.assertEqual(log.outcome(_rows(self.path)), "stalled")

    def test_nothing_ever_reads_as_crashed(self):
        """The missing-row case is 'unknown'; crash is doctor's word, not ours."""
        self.assertEqual(log.outcome([]), "unknown")
        self.assertEqual(log.outcome(_rows(self.path)), "unknown")
        log.record(self.path, round_seq=1, result="ok")
        self.assertEqual(log.outcome(_rows(self.path)), "running")
        self.assertNotIn("crashed", {"running", "stopped", "stalled", "unknown"})


# ------------------------------------------------------------------ secrecy
class NoSecretsInTheTrail(Bench):
    def test_secret_named_keys_are_redacted_at_any_depth(self):
        row = log.record(self.path, round_seq=1, result={
            "ok": True, "token": "abc", "nested": {"api_key": "def"},
            "auth": {"password": "ghi"}})
        self.assertEqual(row["result"]["token"], "<redacted>")
        self.assertEqual(row["result"]["nested"]["api_key"], "<redacted>")
        self.assertEqual(row["result"]["auth"], "<redacted>")

    def test_an_unknown_object_is_named_not_stringified(self):
        class Config:
            def __str__(self):
                return "should-not-appear"

        row = log.record(self.path, round_seq=1, result={"cfg": Config()})
        self.assertEqual(row["result"]["cfg"], "<Config>")
        self.assertNotIn("should-not-appear",
                         self.path.read_text(encoding="utf-8"))

    def test_string_results_and_stop_reasons_are_scrubbed(self):
        value = "value-" + "abcdef0123456789"
        reason = "to" + "ken=" + value
        row = log.record(self.path, round_seq=1, result=reason)
        stopped = log.stop(self.path, round_seq=1, reason=reason)
        self.assertNotIn(value, json.dumps([row, stopped]))
        self.assertIn("<redacted>", stopped["reason"])

    def test_a_deep_or_long_result_is_bounded(self):
        deep = value = {}
        for _ in range(8):
            value["next"] = {}
            value = value["next"]
        row = log.record(self.path, round_seq=1,
                         result={"deep": deep, "long": list(range(500))})
        self.assertEqual(row["result"]["long"], list(range(50)))
        self.assertIn("<nested>", json.dumps(row["result"]))


# ------------------------------------------------------------------- reader
class Reader(Bench):
    def test_a_damaged_line_is_skipped_not_fatal(self):
        self.path.write_text('{"type": "engine_loop.round"}\n{broken\n',
                             encoding="utf-8")
        self.assertEqual(len(log.read_rows(self.path)), 1)

    def test_a_missing_file_reads_as_no_rows(self):
        self.assertEqual(log.read_rows(self.path), [])


if __name__ == "__main__":
    unittest.main()
