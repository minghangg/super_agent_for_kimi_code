"""#160: rotation bounds, the discarded range, and the lossless ledger split.

What these cases hold, in the ticket's own order
-----------------------------------------------
1. **``ledger.jsonl`` stops growing without bound** — twelve simulated months of
   writes leave a live file holding one month, not twelve.
2. **History is not lost** — the row count across every part is the same before
   and after a split, byte for byte.
3. **Rotation records the range it discarded** — the fresh segment's first row
   names ``{lo, hi}``, and they equal the old segment's first/last ``seq``.
4. **The bounds are configurable** — ``logs.events_max_lines = 100`` rotates at
   100 rows.
5. **An unconfigured deployment behaves as before** — no ``logs`` section, and
   ``store.max_event_lines`` still decides (that key predates the section).
6. **A bad line is reported, not silently dropped** — the split says how many
   rows it carried that do not parse.
7. **The three existing rotations do not regress** — ``outbox`` still keeps
   exactly two segments, and ``wss_bus_events`` still rotates on bytes.

Plus the reader side, which is what makes the split safe rather than merely
bounded: every reader of ``ledger.jsonl`` must see the archives too, or a
month boundary silently deletes history from the statistics. One case per
reader (``rotation``, ``decide_watch`` receipt check, liveness seeding, the
live-offset reset), because a single missed reader is the whole risk.

Run: ``python -m pytest tests/test_iss160_rotation.py -q``
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from super_agent import ledger_split, log_rotate, session_ledger
from super_agent.store import Store


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _row_count(path: Path) -> int:
    if not path.is_file():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines()
               if line.strip())


class Bench(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


# ---------------------------------------------------------------- 判据 1 / 2
class TestLedgerSplit(Bench):
    def _write(self, root: Path, month: str, count: int) -> None:
        for index in range(count):
            ledger_split.append(root, {"t": f"{month}-01T00:00:{index % 60:02d}",
                                       "role": "worker", "act": "comment",
                                       "ok": True}, split="monthly")

    def test_twelve_months_leave_one_month_in_the_live_file(self):
        """判据 1: after a year of writes the live file holds one month."""
        for month in range(1, 13):
            self._write(self.root, f"2026-{month:02d}", 3)
        live = ledger_split.active_path(self.root)
        self.assertEqual(_row_count(live), 3)
        self.assertEqual(len(ledger_split.archives(self.root)), 11)

    def test_history_is_not_lost_by_a_split(self):
        """判据 2: the total row count is identical before and after."""
        for month in range(1, 6):
            self._write(self.root, f"2026-{month:02d}", 4)
        rows, bad = ledger_split.read_rows(self.root)
        self.assertEqual(bad, 0)
        self.assertEqual(len(rows), 20)

    def test_a_split_does_not_rewrite_the_archived_bytes(self):
        """判据 2, exact: the archive is the same bytes, row for row."""
        self._write(self.root, "2026-01", 5)
        live = ledger_split.active_path(self.root)
        before = live.read_bytes()
        self._write(self.root, "2026-02", 1)
        archived = self.root / "ledger-2026-01.jsonl"
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes(), before)

    def test_the_live_file_is_always_the_month_being_written(self):
        self._write(self.root, "2026-01", 2)
        self._write(self.root, "2026-02", 2)
        live = _rows(ledger_split.active_path(self.root))
        self.assertEqual({row["t"][:7] for row in live}, {"2026-02"})

    def test_split_off_keeps_one_file(self):
        self._write(self.root, "2026-01", 2)
        for index in range(2):
            ledger_split.append(self.root, {"t": f"2026-02-01T00:00:0{index}"},
                                split="none")
        self.assertEqual(ledger_split.archives(self.root), [])
        self.assertEqual(_row_count(ledger_split.active_path(self.root)), 4)

    def test_a_backfill_does_not_overwrite_an_existing_archive(self):
        """Two archives for one month get distinct names, so neither is lost."""
        taken = {"ledger-2026-01.jsonl"}
        self.assertEqual(ledger_split.archive_name("2026-01", taken),
                         "ledger-2026-01-2.jsonl")

    def test_row_shape_is_untouched(self):
        """The ledger's append-only contract: the row lands exactly as given."""
        ledger_split.append(self.root, {"t": "2026-01-01T00:00:00", "role": "pm"},
                            split="monthly")
        row = _rows(ledger_split.active_path(self.root))[0]
        self.assertEqual(row, {"t": "2026-01-01T00:00:00", "role": "pm"})


# -------------------------------------------------------------------- 判据 6
class TestBadLines(Bench):
    def test_a_bad_line_is_counted_and_carried(self):
        """判据 6: a split reports the rows it could not parse, and keeps them."""
        live = ledger_split.active_path(self.root)
        live.write_text('{"t": "2026-01-01T00:00:00"}\nnot json\n',
                        encoding="utf-8")
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                      split="monthly")
        self.assertEqual(result["bad"], 1)
        archived = self.root / "ledger-2026-01.jsonl"
        self.assertIn("not json", archived.read_text(encoding="utf-8"))

    def test_no_split_means_no_bad_count(self):
        """A normal append must not scan the file, so it cannot invent a count."""
        result = ledger_split.append(self.root, {"t": "2026-01-01T00:00:00"},
                                     split="monthly")
        self.assertEqual(result["bad"], 0)
        self.assertEqual(result["archived_to"], "")

    def test_an_unreadable_segment_is_reported_not_skipped(self):
        """``read_rows`` says which part it could not read (fail_loud §2.3).

        A directory where the archive should be is a real "cannot open" that no
        mock can fake more honestly: ``open`` raises ``IsADirectoryError``.
        """
        errors: list[str] = []
        broken = self.root / "ledger-2026-01.jsonl"
        broken.mkdir()
        rows, _bad = ledger_split.read_rows(self.root, segments=[broken],
                                            errors=errors)
        self.assertEqual(rows, [])
        self.assertTrue(errors)
        self.assertIn("读不出", errors[0])


# -------------------------------------------------------------------- 判据 3
class TestRotationMarker(Bench):
    def test_seq_range_is_recorded_in_the_fresh_segment(self):
        """判据 3: the new segment's first row carries the old ``{lo, hi}``."""
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps({"seq": n, "type": "x"}) + "\n"
                                for n in range(11, 21)), encoding="utf-8")
        result = log_rotate.rotate(path)
        self.assertTrue(result["recorded"])
        self.assertEqual((result["lo"], result["hi"], result["basis"]),
                         (11, 20, "seq"))
        first = _rows(path)[0]
        self.assertEqual(first["type"], log_rotate.MARKER_TYPE)
        self.assertEqual((first["lo"], first["hi"]), (11, 20))

    def test_row_numbers_are_recorded_when_there_is_no_seq(self):
        """The engine's own stream has no ``seq``; row numbers are its truth."""
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps({"type": "x", "i": i}) + "\n"
                                for i in range(5)), encoding="utf-8")
        result = log_rotate.rotate(path)
        self.assertEqual((result["lo"], result["hi"], result["basis"]),
                         (1, 5, "index"))

    def test_two_rotations_report_each_its_own_rows(self):
        """A marker is bookkeeping: rotating twice must not re-report the old range."""
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps({"seq": n}) + "\n" for n in range(1, 4)),
                        encoding="utf-8")
        log_rotate.rotate(path)
        path.write_text(path.read_text(encoding="utf-8") +
                        "".join(json.dumps({"seq": n}) + "\n" for n in range(4, 7)),
                        encoding="utf-8")
        result = log_rotate.rotate(path)
        self.assertEqual((result["lo"], result["hi"]), (4, 6))

    def test_an_empty_file_rotates_without_a_marker(self):
        """A marker naming an empty range would read as "rows were dropped"."""
        path = self.root / "events.jsonl"
        path.write_text("", encoding="utf-8")
        result = log_rotate.rotate(path)
        self.assertFalse(result["recorded"])
        self.assertEqual(_row_count(path), 0)

    def test_two_segments_are_kept_and_the_third_is_dropped(self):
        """判据 7's shape: at most three files, the oldest removed."""
        path = self.root / "events.jsonl"
        for generation in range(1, 5):
            path.write_text(json.dumps({"seq": generation}) + "\n", encoding="utf-8")
            log_rotate.rotate(path)
        self.assertTrue(path.is_file())
        self.assertTrue((self.root / "events.jsonl.1").is_file())
        self.assertTrue((self.root / "events.jsonl.2").is_file())
        self.assertEqual(sorted(p.name for p in self.root.glob("events.jsonl*")),
                         ["events.jsonl", "events.jsonl.1", "events.jsonl.2"])


# ---------------------------------------------------------------- 判据 4 / 5
class TestStoreUsesTheBounds(Bench):
    def test_rotation_happens_at_the_configured_line_count(self):
        """判据 4: 100 configured ⇒ the file never holds more than 100 rows."""
        limits = log_rotate.limits({"logs": {"events_max_lines": 100}})
        self.assertEqual(limits["events_max_lines"], 100)
        store = Store(self.root, max_event_lines=limits["events_max_lines"])
        for index in range(101):
            store.log_event({"type": "x", "i": index})
        self.assertTrue((self.root / "events.jsonl.1").is_file())
        self.assertLessEqual(_row_count(self.root / "events.jsonl"), 100)

    def test_an_unconfigured_store_keeps_its_historical_limit(self):
        """判据 5: ``store.max_event_lines`` still decides when ``logs`` is absent."""
        limits = log_rotate.limits({"store": {"max_event_lines": 20}})
        self.assertEqual(limits["events_max_lines"], 20)
        self.assertEqual(limits["outbox_max_lines"], 5_000)

    def test_logs_wins_over_store(self):
        limits = log_rotate.limits({"logs": {"events_max_lines": 30},
                                    "store": {"max_event_lines": 20}})
        self.assertEqual(limits["events_max_lines"], 30)

    def test_outbox_rotation_is_unchanged(self):
        """判据 7: the outbox keeps exactly two segments behind the live one."""
        store = Store(self.root, max_outbox_lines=5)
        for index in range(30):
            store.log_outbox({"type": "x", "i": index})
        self.assertTrue((self.root / "outbox.jsonl.1").is_file())
        self.assertTrue((self.root / "outbox.jsonl.2").is_file())
        rows = _rows(self.root / "outbox.jsonl")
        data = [row for row in rows if not log_rotate.is_marker(row)]
        self.assertLessEqual(len(data), 5)

    def test_the_marker_row_does_not_eat_one_row_of_every_segment(self):
        """The marker occupies line 1, so the segment still holds ``limit`` data rows."""
        store = Store(self.root, max_event_lines=10)
        for index in range(20):
            store.log_event({"type": "x", "i": index})
        rows = _rows(self.root / "events.jsonl")
        data = [row for row in rows if not log_rotate.is_marker(row)]
        self.assertEqual(len(data), 10)
        self.assertEqual(len(rows), 11)

    def test_a_bad_ledger_split_setting_is_refused(self):
        with self.assertRaises(log_rotate.LogRotateError):
            log_rotate.limits({"logs": {"ledger_split": "week"}})

    def test_config_validate_refuses_a_bad_bound(self):
        from super_agent import config

        with self.assertRaises(config.ConfigError):
            config.load(None, {"logs": {"events_max_lines": 3}})
        with self.assertRaises(config.ConfigError):
            config.load(None, {"logs": {"events_max_lines": True}})
        with self.assertRaises(config.ConfigError):
            config.load(None, {"logs": {"ledger_split": "week"}})
        with self.assertRaises(config.ConfigError):
            config.load(None, {"logs": "monthly"})
        # A legal section passes and is not rewritten with defaults: a shipped
        # default would outrank a deployment's existing ``store`` value.
        cfg = config.load(None, {"logs": {"ledger_split": "none"}})
        self.assertEqual(cfg["logs"], {"ledger_split": "none"})


# ------------------------------------------------------------------- readers
class TestReadersSeeEveryPart(Bench):
    def test_session_ledger_writes_through_the_split(self):
        """The CLI-side writer splits too, so one policy owns the file."""
        cfg = {"engine": {"session_state_dir": str(self.root)}}
        session_ledger.ledger({"role": "worker", "act": "comment", "ok": True},
                              cfg=cfg)
        live = ledger_split.active_path(self.root)
        self.assertTrue(live.is_file())
        self.assertEqual(_rows(live)[0]["act"], "comment")

    def test_rotation_sees_an_archived_ctx_reading(self):
        """``rotation`` reads the archives, or ``old_ctx`` would be empty."""
        from super_agent import rotation

        archived = self.root / "ledger-2026-01.jsonl"
        archived.write_text(json.dumps({"t": "2026-01-05T10:00:00", "act": "ctx-gate",
                                        "note": "key=wk-x ctx=65.9% verdict=warn"}) + "\n",
                            encoding="utf-8")
        rows = rotation._ledger_rows(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["act"], "ctx-gate")

    def test_rotation_refuses_when_a_part_cannot_be_read(self):
        """An unreadable part must not read as "no ctx reading"."""
        from super_agent import rotation

        broken = self.root / "ledger-2026-01.jsonl"
        broken.mkdir()
        with self.assertRaises(rotation.RotationIncomplete):
            rotation._ledger_rows(self.root)

    def test_decide_watch_receipts_span_the_archive(self):
        """A receipt written before the month boundary still counts."""
        from super_agent import decide_watch as dw

        archived = self.root / "ledger-2026-01.jsonl"
        archived.write_text(json.dumps({"t": "2026-01-31T23:59:59", "role": "pm",
                                        "act": "comment", "repo": "o/r",
                                        "issue": 7, "ok": True}) + "\n",
                            encoding="utf-8")
        dw._LEDGER_CACHE.clear()
        with mock.patch.object(dw, "_delivery_paths",
                               return_value={"ledger": self.root / "ledger.jsonl"}):
            stamp = dw._norm_dt("2026-01-31T23:00:00").timestamp()
            self.assertTrue(dw.has_pm_receipt("o/r", 7, after_ts=stamp))
        dw._LEDGER_CACHE.clear()

    def test_liveness_offset_resets_when_the_file_shrinks(self):
        """判据: a month boundary must not leave the cursor past the new file."""
        from super_agent.decide_watch_parts import liveness

        live = ledger_split.active_path(self.root)
        live.write_text(json.dumps({"t": "2026-02-01T00:00:00", "role": "worker",
                                    "act": "comment", "repo": "o/r", "issue": 7,
                                    "ok": True}) + "\n", encoding="utf-8")
        bindings = {"o/r#7": {"worker": "session_x"}}
        with mock.patch.object(liveness, "_path", return_value=live):
            hot, offset = liveness._liveness_hot_signals(bindings, 999_999)
        self.assertEqual(offset, live.stat().st_size)
        self.assertTrue(hot)


# ------------------------------------------------- QA 7298626800 round-2 fixes
class TestBothEventWritersShareTheBound(Bench):
    """QA P0-1: two writers, one bound.

    ``session_ledger.emit`` and ``sess_events.emit`` append to the same
    ``events.jsonl``. Before this, only the first read the configuration, so a
    deployment that set 10 still got 10 000 whenever ``dispatch_cli`` recorded a
    create or a restore.
    """

    CFG = {"logs": {"events_max_lines": 10}}  # noqa: RUF012  只读常量

    def test_sess_events_honours_the_configured_bound(self):
        from super_agent import sess_events

        for index in range(25):
            sess_events.emit("session.created", root=str(self.root),
                             cfg=self.CFG, sid=f"session_c{index}")
        live = self.root / "events.jsonl"
        self.assertTrue((self.root / "events.jsonl.1").is_file())
        self.assertLessEqual(log_rotate.data_rows(live), 10)

    def test_both_writers_count_the_same_file(self):
        from super_agent import sess_events, session_ledger

        for index in range(11):
            session_ledger.emit("session.created", cfg=dict(
                self.CFG, engine={"session_state_dir": str(self.root)}),
                sid=f"session_a{index}")
        for index in range(25):
            sess_events.emit("session.created", root=str(self.root),
                             cfg=self.CFG, sid=f"session_b{index}")
        self.assertLessEqual(
            log_rotate.data_rows(self.root / "events.jsonl"), 10)

    def test_the_default_constant_does_not_outrank_the_configuration(self):
        """An untouched ``MAX_EVENT_LINES`` is "unset", not "configured to 10 000"."""
        self.assertEqual(session_ledger.MAX_EVENT_LINES,
                         log_rotate.DEFAULT_EVENT_MAX_LINES)
        self.assertEqual(
            log_rotate.event_line_limit(self.CFG,
                                        override=session_ledger.MAX_EVENT_LINES), 10)

    def test_a_narrowed_constant_still_wins(self):
        """``tests/test_session_events.py`` sets it to 2; that must keep working."""
        from super_agent import sess_events

        original = sess_events.MAX_EVENT_LINES
        try:
            sess_events.MAX_EVENT_LINES = 2
            self.assertEqual(sess_events.event_line_limit(), 2)
        finally:
            sess_events.MAX_EVENT_LINES = original


class TestStoreCountsTheDisk(Bench):
    """QA P0-1 second half: the bound follows the file, not a memory counter."""

    def test_a_second_writer_does_not_desynchronise_the_count(self):
        from super_agent import session_ledger

        store = Store(self.root, max_event_lines=10)
        for index in range(5):
            store.log_event({"type": "x", "i": index})
        cfg = {"logs": {"events_max_lines": 10},
               "engine": {"session_state_dir": str(self.root)}}
        for index in range(6):
            session_ledger.emit("session.created", cfg=cfg, sid=f"session_{index}")
        live = self.root / "events.jsonl"
        self.assertLessEqual(log_rotate.data_rows(live), 10)
        self.assertTrue((self.root / "events.jsonl.1").is_file())


class TestSplitUnderAnOpenHandle(Bench):
    """QA P0-2: Windows refuses to rename a file someone holds open.

    Renaming therefore fails exactly when the ledger is busy — which is the only
    time a split happens. The fix copies to the archive, verifies the byte count,
    then truncates, so an open handle is irrelevant.
    """

    def test_a_split_succeeds_while_another_writer_holds_the_file(self):
        for index in range(3):
            ledger_split.append(self.root, {"t": f"2026-01-0{index + 1}T00:00:00"},
                                split="monthly")
        live = ledger_split.active_path(self.root)
        with open(live, "a", encoding="utf-8") as held:
            held.write('{"t":"2026-01-09T00:00:00"}\n')
            held.flush()
            result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                         split="monthly")
        self.assertEqual(result["archived_to"], "ledger-2026-01.jsonl")
        rows, _bad = ledger_split.read_rows(self.root)
        self.assertEqual(len(rows), 5, "归档 + 当月合计必须一行不少")

    def test_a_refused_split_is_a_named_error_not_a_bare_oserror(self):
        """``issue_cli`` catches ``SessionLedgerError``; a raw ``PermissionError`` escapes it."""
        from super_agent import ledger_lock

        self.assertTrue(issubclass(ledger_lock.LedgerLockError, RuntimeError))

    def test_an_incomplete_archive_never_truncates_the_live_file(self):
        """A short write must not become "history deleted"."""
        for index in range(3):
            ledger_split.append(self.root, {"t": f"2026-01-0{index + 1}T00:00:00"},
                                split="monthly")
        live = ledger_split.active_path(self.root)
        before = live.read_bytes()
        real = Path.write_bytes

        def short_write(self_path, data):
            real(self_path, data[:2])

        with mock.patch.object(Path, "write_bytes", short_write),                 self.assertRaises(ledger_split.LedgerSplitError):
            ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                split="monthly")
        self.assertEqual(live.read_bytes(), before, "未截断，历史仍在当月文件里")


class TestEveryLedgerReaderSeesTheFamily(Bench):
    """QA P0-3: a split that only three readers understand is a split for nobody."""

    def _spread(self) -> Path:
        row = {"who": "wk", "act": "comment", "out": "ok", "repo": "o/r"}
        for index in range(3):
            ledger_split.append(self.root, dict(row, t=f"2026-01-0{index + 1}T00:00:00"),
                                split="monthly")
        ledger_split.append(self.root, dict(row, t="2026-02-01T00:00:00"),
                            split="monthly")
        return ledger_split.active_path(self.root)

    def test_an_import_recognises_a_row_that_lives_in_an_archive(self):
        """Re-importing an exported row must be a no-op, not a duplicate."""
        from super_agent import workbench_ledger_io as io

        live = self._spread()
        text = json.dumps({"t": "2026-01-02T00:00:00", "who": "wk",
                           "act": "comment", "out": "ok", "repo": "o/r"}) + "\n"
        out = io.import_rows(live, text, repo="o/r", known={"o/r"})
        self.assertEqual(out["evidence"]["appended"], 0)
        self.assertEqual(out["evidence"]["duplicates"], 1)

    def test_an_export_reports_the_whole_history(self):
        from super_agent import workbench_ledger_io as io

        live = self._spread()
        self.assertEqual(io.export(live)["evidence"]["total_rows"], 4)

    def test_an_unreadable_segment_refuses_the_import(self):
        """ "Could not read" must not become "nothing existed"."""
        from super_agent import workbench_ledger_io as io

        live = self._spread()
        broken = self.root / "ledger-2026-01.jsonl"
        broken.unlink()
        broken.mkdir()
        out = io.import_rows(live, '{"t":"2026-02-02T00:00:00","who":"wk",'
                                   '"act":"comment","out":"ok","repo":"o/r"}\n',
                             repo="o/r", known={"o/r"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "ledger_unreadable")

    def test_the_audit_tail_reader_lists_the_monthly_archives(self):
        """The page's segment list must include ``ledger-YYYY-MM.jsonl``."""
        from super_agent import workbench_jsonl_tail as tail

        self._spread()
        found = tail._segments(ledger_split.active_path(self.root))
        names = [p.name for p in found]
        self.assertIn("ledger-2026-01.jsonl", names)
        self.assertIn("ledger.jsonl", names)

    def test_the_page_puts_the_live_file_first(self):
        """``locate`` promises newest first, so the live file must come first."""
        from super_agent import workbench_jsonl_tail as tail

        self._spread()
        found = tail._segments(ledger_split.active_path(self.root))
        self.assertEqual(found[0].name, "ledger.jsonl")
        self.assertEqual(found[-1].name, "ledger-2026-01.jsonl")

    def test_the_tail_reader_does_not_look_for_months_on_other_streams(self):
        from super_agent import workbench_jsonl_tail as tail

        self.assertEqual(tail._segments(self.root / "events.jsonl"), [])


class TestMarkerIsNotAnEvent(Bench):
    """QA P1-1: the rotation marker is bookkeeping, not a lifecycle event."""

    def test_replay_does_not_count_the_marker(self):
        from super_agent import log_rotate, session_events

        path = self.root / "events.jsonl"
        path.write_text("".join(
            json.dumps({"seq": n, "type": "session.created", "sid": f"session_{n}",
                        "at": f"2026-12-01T00:00:0{n}+00:00"}) + "\n"
            for n in range(1, 4)), encoding="utf-8")
        log_rotate.rotate(path)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": 4, "type": "session.created",
                                 "sid": "session_4",
                                 "at": "2026-12-01T00:00:04+00:00"}) + "\n")
        rows, _missing = session_events.read_stream(path)
        state = session_events.replay(rows)
        self.assertEqual(len(rows), 4)
        self.assertEqual(state["applied"], 4)
        self.assertEqual(len(state["sessions"]), 4)


class TestMonthComesFromTheLastDatedRow(Bench):
    """QA P2: a last row without ``t`` must not leave the file unsplit.

    The round-1 fix used the file's mtime, which is a fact about the filesystem:
    a January file touched today would be archived as this month. The month now
    comes from the last row **that carries one**.
    """

    def test_a_trailing_row_without_t_still_splits(self):
        live = ledger_split.active_path(self.root)
        live.write_text('{"t":"2026-01-15T00:00:00","a":1}\n{"note":"no t"}\n',
                        encoding="utf-8")
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                     split="monthly")
        self.assertEqual(result["archived_to"], "ledger-2026-01.jsonl")

    def test_mtime_does_not_decide_the_month(self):
        """A January file with a current mtime still archives as January."""
        live = ledger_split.active_path(self.root)
        live.write_text('{"t":"2026-01-15T00:00:00"}\n{"note":"no t"}\n',
                        encoding="utf-8")
        os.utime(live, None)                  # mtime = now, deliberately
        self.assertEqual(ledger_split._last_month(live), "2026-01")


# --------------------------------------- QA 7299538210 round-3: the copy window
class TestNothingArrivesLostBetweenCopyAndTruncate(Bench):
    """QA 新-1: a row landing inside the copy→truncate window must survive.

    ``LedgerLock`` only covers writers that go through ``ledger_split.append``.
    The workbench importer appends through ``workbench_config_write`` and does
    not take it, so a row can land after ``read_bytes()`` and before the
    truncate. Losing it would be **silent** — worse than the rename failure this
    replaced, which at least raised.
    """

    def _seed(self, count: int = 3) -> Path:
        for index in range(count):
            ledger_split.append(self.root, {"t": f"2026-01-0{index + 1}T00:00:00",
                                            "i": index}, split="monthly")
        return ledger_split.active_path(self.root)

    def _append_mid_window(self, live: Path, rows: list[dict]) -> None:
        """Land ``rows`` on the live file right after the archive is written."""
        real_write = Path.write_bytes
        state = {"fired": False}

        def hooked(target, data):
            written = real_write(target, data)
            if target.name.startswith("ledger-") and not state["fired"]:
                state["fired"] = True
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write("".join(json.dumps(row) + "\n" for row in rows))
            return written

        Path.write_bytes = hooked
        try:
            ledger_split.append(self.root, {"t": "2026-02-01T00:00:00", "i": "feb"},
                                split="monthly")
        finally:
            Path.write_bytes = real_write

    def test_a_row_that_arrives_mid_split_reaches_the_archive(self):
        live = self._seed()
        self._append_mid_window(live, [{"t": "2026-01-25T00:00:00", "i": "EXTERNAL"}])
        found = [row.get("i") for row in ledger_split.read_rows(self.root)[0]]
        self.assertEqual(found, [0, 1, 2, "EXTERNAL", "feb"])

    def test_two_rows_arriving_mid_split_both_survive(self):
        live = self._seed(2)
        self._append_mid_window(live, [
            {"t": "2026-01-20T00:00:00", "i": "WIN1"},
            {"t": "2026-01-21T00:00:00", "i": "WIN2"}])
        found = [row.get("i") for row in ledger_split.read_rows(self.root)[0]]
        self.assertEqual(found, [0, 1, "WIN1", "WIN2", "feb"])

    def test_a_rewritten_live_file_is_refused_not_truncated(self):
        """If the file no longer starts with the archived bytes, refuse to cut."""
        live = self._seed(1)
        real_write = Path.write_bytes
        state = {"fired": False}

        def hooked(target, data):
            written = real_write(target, data)
            if target.name.startswith("ledger-") and not state["fired"]:
                state["fired"] = True
                live.write_text('{"t":"1999-01-01T00:00:00","i":"REPLACED"}\n',
                                encoding="utf-8")
            return written

        Path.write_bytes = hooked
        try:
            with self.assertRaises(ledger_split.LedgerSplitError):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                    split="monthly")
        finally:
            Path.write_bytes = real_write
        self.assertEqual(live.read_text(encoding="utf-8").count("\n"), 1,
                         "拒绝时当月文件必须原样保留")


class TestBothWritersCountTheSameRows(Bench):
    """QA 新-2: physical lines vs data rows made every segment hold ``limit - 1``."""

    def _segments(self, root: Path) -> list[tuple[int, int]]:
        out = []
        for name in ("events.jsonl.2", "events.jsonl.1", "events.jsonl"):
            path = root / name
            if path.is_file():
                with open(path, "rb") as fh:
                    physical = sum(1 for _ in fh)
                out.append((physical, log_rotate.data_rows(path)))
        return out

    def test_the_two_writers_fill_segments_identically(self):
        from super_agent import sess_events

        cfg = {"logs": {"events_max_lines": 10}}
        for index in range(35):
            session_ledger.emit("session.created",
                                cfg=dict(cfg, engine={
                                    "session_state_dir": str(self.root)}),
                                sid=f"session_{index}")
        ledger_side = self._segments(self.root)
        store_root = self.root / "store"
        store = Store(store_root, max_event_lines=10)
        for index in range(35):
            store.log_event({"type": "x", "i": index})
        self.assertEqual(ledger_side, self._segments(store_root))
        # sess_events goes through the same counting function.
        self.assertTrue(hasattr(sess_events, "event_line_limit"))

    def test_a_sealed_segment_holds_the_configured_number_of_data_rows(self):
        for index in range(35):
            session_ledger.emit("session.created",
                                cfg={"logs": {"events_max_lines": 10},
                                     "engine": {"session_state_dir": str(self.root)}},
                                sid=f"session_{index}")
        sealed = [data for name, (_phys, data) in
                  zip(("events.jsonl.2", "events.jsonl.1"),
                      self._segments(self.root)[:2])]
        self.assertEqual(sealed, [10, 10])


# ------------------------- QA 7299985708 round-4: every corner of the split path
class TestTheSplitPathCorners(Bench):
    """QA 新-a／新-b／新-c, plus the corners around them.

    The pattern this round is meant to break: a fix on the main path that adds a
    defect on a path nobody re-ran. So every corner of "archive, then empty" is a
    case here — exhausted retries, a partial read, an unreadable archive, an empty
    file, a single row, a month boundary, and a bad line that lands mid-window.
    """

    def _seed(self, count: int = 3) -> Path:
        for index in range(count):
            ledger_split.append(self.root, {"t": f"2026-01-0{index + 1}T00:00:00",
                                            "i": index}, split="monthly")
        return ledger_split.active_path(self.root)

    # ------------------------------------------------------- 新-a: retries out
    def test_an_exhausted_swap_leaves_no_row_in_two_places(self):
        """QA 新-a: the archive is rolled back, so the family does not grow.

        A peer appending on every read never lets the swap converge. The honest
        answer is an error **and** the disk as it was: before this fix the live
        file's rows were archived five times over, 3 rows became 17.
        """
        live = self._seed()
        real = Path.read_bytes
        calls = {"n": 0}

        def patched(path):
            data = real(path)
            if path == live and calls["n"] < 6:
                calls["n"] += 1
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": "2026-01-25T00:00:00",
                                         "i": f"W{calls['n']}"}) + "\n")
            return data

        Path.read_bytes = patched
        try:
            with self.assertRaises(ledger_split.LedgerSplitError):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00",
                                                "i": "feb"}, split="monthly")
        finally:
            Path.read_bytes = real
        self.assertFalse((self.root / "ledger-2026-01.jsonl").exists(),
                         "回退必须撤掉本单新建的归档，0 字节同名档也会挡住下次切分")
        rows = [row.get("i") for row in ledger_split.read_rows(self.root)[0]]
        self.assertEqual(rows, [0, 1, 2, "W1", "W2", "W3", "W4", "W5", "W6"],
                         "当月文件原样保留（含窗口期真实到达的行），归档不重复")

    def test_the_next_split_still_works_after_a_refused_one(self):
        """The rollback must not poison the name: a retry archives as ``-01``."""
        live = self._seed(2)
        real = Path.read_bytes
        calls = {"n": 0}

        def patched(path):
            data = real(path)
            if path == live and calls["n"] < 6:
                calls["n"] += 1
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": "2026-01-20T00:00:00",
                                         "i": f"X{calls['n']}"}) + "\n")
            return data

        Path.read_bytes = patched
        try:
            with self.assertRaises(ledger_split.LedgerSplitError):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                    split="monthly")
        finally:
            Path.read_bytes = real
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                     split="monthly")
        self.assertEqual(result["archived_to"], "ledger-2026-01.jsonl")

    def test_a_refused_swap_keeps_a_backfilled_archive_intact(self):
        """Rollback cuts the archive back, never rewrites or recreates it."""
        live = self._seed(2)
        backfill = self.root / "ledger-2026-01.jsonl"
        backfill.write_text('{"t":"2026-01-09T00:00:00","i":"OLD"}\n',
                            encoding="utf-8")
        before = backfill.read_bytes()
        real = Path.read_bytes
        calls = {"n": 0}

        def patched(path):
            data = real(path)
            if path == live and calls["n"] < 6:
                calls["n"] += 1
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": "2026-01-20T00:00:00"}) + "\n")
            return data

        Path.read_bytes = patched
        try:
            with self.assertRaises(ledger_split.LedgerSplitError):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                    split="monthly")
        finally:
            Path.read_bytes = real
        self.assertEqual(backfill.read_bytes(), before,
                         "已有归档必须回到入场字节，不是清空也不是保留半截")

    def test_a_partial_read_raises_instead_of_truncating(self):
        """A short archive write is a refusal, and the live file is untouched."""
        live = self._seed(3)
        before = live.read_bytes()
        real = Path.write_bytes

        def short_write(path, data):
            real(path, data[:4])

        Path.write_bytes = short_write
        try:
            with self.assertRaises(ledger_split.LedgerSplitError):
                ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                    split="monthly")
        finally:
            Path.write_bytes = real
        self.assertEqual(live.read_bytes(), before)
        self.assertFalse((self.root / "ledger-2026-01.jsonl").exists(),
                         "写不完整的归档不得留下同名档")

    # ---------------------------------------------------- 新-b: the bad count
    def test_a_bad_line_inside_the_window_is_counted(self):
        """QA 新-b: counting must cover the bytes the archive ends up with."""
        live = self._seed(3)
        real = Path.write_bytes
        state = {"fired": False}

        def hooked(path, data):
            written = real(path, data)
            if not state["fired"] and path.name.startswith("ledger-2026-01"):
                state["fired"] = True
                with open(live, "a", encoding="utf-8") as fh:
                    fh.write("THIS IS NOT JSON\n")
            return written

        Path.write_bytes = hooked
        try:
            result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                         split="monthly")
        finally:
            Path.write_bytes = real
        archived = self.root / result["archived_to"]
        bad_lines = sum(1 for line in archived.read_text(encoding="utf-8").splitlines()
                        if line.strip() and not line.startswith("{"))
        self.assertEqual(bad_lines, 1)
        self.assertEqual(result["bad"], 1, "窗口期坏行必须进 bad，否则调用方少报一条")

    # ------------------------------------------------------------- new-c: OSError
    def test_an_unreadable_event_segment_is_a_named_refusal(self):
        """QA 新-c: ``issue_cli`` only catches ``SessionLedgerError``."""
        (self.root / "events.jsonl").mkdir()
        cfg = {"engine": {"session_state_dir": str(self.root)}}
        with self.assertRaises(session_ledger.SessionLedgerError) as caught:
            session_ledger.emit("session.created", cfg=cfg, sid="session_x")
        self.assertIn("事件写入失败", str(caught.exception))

    def test_an_unreadable_ledger_is_a_named_refusal(self):
        """The sibling path: ``ledger()`` must not leak a bare ``OSError``."""
        (self.root / "ledger.jsonl").mkdir()
        cfg = {"engine": {"session_state_dir": str(self.root)}}
        with self.assertRaises(session_ledger.SessionLedgerError) as caught:
            session_ledger.ledger({"role": "worker"}, cfg=cfg)
        self.assertIn("台账写入失败", str(caught.exception))

    # ------------------------------------------------------- empty / one row
    def test_an_empty_live_file_is_not_split(self):
        live = ledger_split.active_path(self.root)
        live.write_text("", encoding="utf-8")
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                     split="monthly")
        self.assertEqual(result["archived_to"], "", "空文件没有月份可归档")
        self.assertEqual(_row_count(live), 1)

    def test_a_single_row_splits_byte_for_byte(self):
        live = self._seed(1)
        before = live.read_bytes()
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00"},
                                     split="monthly")
        archived = self.root / result["archived_to"]
        self.assertEqual(archived.read_bytes(), before)
        self.assertEqual(_row_count(live), 1)

    def test_the_boundary_row_decides_the_month_not_the_clock(self):
        """23:59 on the last day and 00:00 on the first land in different files."""
        live = ledger_split.active_path(self.root)
        live.write_text('{"t":"2026-01-31T23:59:59","i":"jan"}\n', encoding="utf-8")
        result = ledger_split.append(self.root, {"t": "2026-02-01T00:00:00",
                                                 "i": "feb"}, split="monthly")
        self.assertEqual(result["archived_to"], "ledger-2026-01.jsonl")
        self.assertEqual([row["i"] for row in ledger_split.read_rows(self.root)[0]],
                         ["jan", "feb"])

    def test_a_row_without_a_timestamp_falls_back_to_today(self):
        """An unstamped row must not archive as the file's month by accident."""
        self._seed(1)
        result = ledger_split.append(self.root, {"i": "no-t"}, split="monthly")
        self.assertEqual(result["archived_to"], "ledger-2026-01.jsonl")
        self.assertEqual(_row_count(self.root / "ledger-2026-01.jsonl"), 1)


if __name__ == "__main__":
    unittest.main()
