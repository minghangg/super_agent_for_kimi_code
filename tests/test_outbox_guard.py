"""``outbox_state.json`` faults are refused, never folded into ``actions={}``.

The state file is the only record of actions that may already have reached the
outside world, plus the per-action attempt counter that enforces at-most-once.
An empty state is the claim "nothing was ever dispatched", so reading a fault as
an empty state is the one mistake that causes a duplicate send.

Three faults, three answers:

* **missing** - a genuinely fresh root: the empty state is legal and the first
  write still initialises the file;
* **transient** (``PermissionError``) - retried, then refused; the file keeps
  its exact bytes and no temporary file is left behind;
* **corrupt** (bad JSON, a top-level list, a wrong-shaped ``actions``) -
  refused with the path and the reason, and again the bytes are untouched.

Every outbox entry point is checked on each fault: ``load_outbox_state``,
``action_attempted``, ``begin_action``, ``recover_outbox``, ``save_outbox_state``
and the health probe ``outbox_problem``. The file is damaged **inside** the
process, after ``Store`` is constructed: ``check_migration`` already refuses a
broken file at startup, and that refusal is a different test.

Run: ``python -m pytest tests/test_outbox_guard.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import outbox_guard
from super_agent.store import Store

GOOD_STATE = {
    "version": 1,
    "actions": {
        "asg_1_wk_1:comment:9001": {
            "action_id": "asg_1_wk_1:comment:9001",
            "status": "in_flight",
            "verb": "comment",
            "attempt": 1,
            "updated_at": 1700000000.0,
        },
    },
    "attempts": {"asg_1_wk_1:comment:9001": 1},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"
        self.store = Store(self.root)
        self.path = self.store.outbox_state_path

    def tearDown(self):
        self.tmp.cleanup()

    def write_bytes(self, payload: bytes) -> bytes:
        self.path.write_bytes(payload)
        return self.path.read_bytes()

    def leftovers(self) -> list[str]:
        """Temporary files the atomic writer could have left behind."""
        return sorted(p.name for p in self.root.iterdir()
                      if p.name.endswith(".tmp"))

    def assert_untouched(self, before: bytes) -> None:
        self.assertEqual(self.path.read_bytes(), before,
                         "the outbox state must keep its exact bytes")
        self.assertEqual(self.leftovers(), [],
                         "no temporary file may be left behind")
        self.assertFalse((self.root / "outbox.jsonl").exists(),
                         "no history row may be written on a refusal")


class TransientIsRefused(Base):
    """A lock is a wait: retried, then refused, and the bytes stay."""

    def setUp(self):
        super().setUp()
        self.before = self.write_bytes(json.dumps(GOOD_STATE).encode("utf-8"))

    def patch_read(self):
        """Make only the outbox path refuse its read, like a held file."""
        real = Path.read_text
        target = str(self.path)
        calls = []

        def flaky(path, *args, **kwargs):
            if str(path) == target:
                calls.append(1)
                raise PermissionError(13, "denied by another process", str(path))
            return real(path, *args, **kwargs)

        Path.read_text = flaky
        self.addCleanup(setattr, Path, "read_text", real)
        return calls

    def test_load_refuses_with_kind_transient(self):
        self.patch_read()
        with self.assertRaises(outbox_guard.OutboxRefused) as ctx:
            self.store.load_outbox_state()
        self.assertEqual(ctx.exception.kind, outbox_guard.TRANSIENT)
        self.assertIn(str(self.path), str(ctx.exception))
        self.assert_untouched(self.before)

    def test_read_is_bounded_not_a_loop(self):
        calls = self.patch_read()
        with self.assertRaises(outbox_guard.OutboxRefused):
            outbox_guard.load(self.path, attempts=3, delay_s=0.0,
                              sleep=lambda _s: None)
        self.assertEqual(len(calls), 3, "attempts are bounded, not a loop")

    def test_every_entry_point_shares_the_gate(self):
        self.patch_read()
        for name, call in (
            ("load_outbox_state", self.store.load_outbox_state),
            ("action_attempted", lambda: self.store.action_attempted(
                "asg_1_wk_1:comment:9001")),
            ("begin_action", lambda: self.store.begin_action(
                "asg_2_wk_1:comment:1", verb="comment")),
            ("recover_outbox", self.store.recover_outbox),
            ("save_outbox_state", lambda: self.store.save_outbox_state(
                {"version": 1, "actions": {}, "attempts": {}})),
        ):
            with self.subTest(entry=name):
                try:
                    call()
                except outbox_guard.OutboxRefused as exc:
                    self.assertEqual(exc.kind, outbox_guard.TRANSIENT)
                else:
                    self.fail(f"{name} folded a transient fault into a value")
        self.assert_untouched(self.before)

    def test_the_health_probe_reports_instead_of_raising(self):
        # A probe is a reporter, not a gate: it answers "why", and an empty
        # answer would read as "healthy".
        self.patch_read()
        problem = self.store.outbox_problem()
        self.assertIn(str(self.path), problem)
        self.assertIn("transient", problem)
        self.assert_untouched(self.before)

    def test_attempted_is_not_zero_on_a_read_fault(self):
        self.patch_read()
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.action_attempted("asg_1_wk_1:comment:9001")

    def test_save_does_not_replace_the_unreadable_file(self):
        self.patch_read()
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.save_outbox_state({"version": 1, "actions": {},
                                          "attempts": {}})
        self.assert_untouched(self.before)


class CorruptIsRefused(Base):
    """Damaged bytes or structure: refused, never rewritten, never quarantined."""

    def assert_corrupt(self, payload: bytes) -> outbox_guard.OutboxRefused:
        before = self.write_bytes(payload)
        with self.assertRaises(outbox_guard.OutboxRefused) as ctx:
            self.store.load_outbox_state()
        self.assertEqual(ctx.exception.kind, outbox_guard.CORRUPT)
        self.assert_untouched(before)
        return ctx.exception

    def test_bad_json_names_the_file_and_the_reason(self):
        exc = self.assert_corrupt(b'{"version": 1, "actions": {')
        self.assertIn("outbox_state.json", str(exc))
        self.assertIn("JSONDecodeError", str(exc))

    def test_top_level_list_is_not_an_empty_actions(self):
        exc = self.assert_corrupt(b"[]")
        self.assertIn("list", str(exc))
        # The dangerous fold would be "no actions, so nothing was dispatched".
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.action_attempted("anything")

    def test_actions_of_the_wrong_type_is_corrupt(self):
        self.assert_corrupt(b'{"version": 1, "actions": [], "attempts": {}}')

    def test_action_record_of_the_wrong_type_is_corrupt(self):
        self.assert_corrupt(b'{"version": 1, "actions": {"a": 1}, "attempts": {}}')

    def test_attempts_of_the_wrong_type_is_corrupt(self):
        self.assert_corrupt(b'{"version": 1, "actions": {}, "attempts": []}')

    def test_non_integer_attempt_counter_is_not_zero(self):
        before = self.write_bytes(json.dumps({
            "version": 1, "actions": {},
            "attempts": {"asg_1:comment:1": "lots"}}).encode("utf-8"))
        with self.assertRaises(outbox_guard.OutboxRefused) as ctx:
            self.store.action_attempted("asg_1:comment:1")
        self.assertEqual(ctx.exception.kind, outbox_guard.CORRUPT)
        self.assert_untouched(before)

    def test_every_unusable_counter_is_refused(self):
        """Only a real ``0`` means "never attempted".

        ``""``, ``-1``, ``True``/``False`` and a float all used to be coerced
        into "no attempt", which is the answer that sends a duplicate. Each one
        is a corrupt counter now, and the file keeps its bytes.
        """
        for bad in ("", -1, -5, True, False, 1.5, "2", [], {}):
            with self.subTest(counter=bad):
                before = self.write_bytes(json.dumps({
                    "version": 1, "actions": {},
                    "attempts": {"asg_1:comment:1": bad}}).encode("utf-8"))
                with self.assertRaises(outbox_guard.OutboxRefused) as ctx:
                    self.store.action_attempted("asg_1:comment:1")
                self.assertEqual(ctx.exception.kind, outbox_guard.CORRUPT)
                self.assertIn("asg_1:comment:1", str(ctx.exception))
                self.assert_untouched(before)

    def test_a_real_zero_is_still_never_attempted(self):
        self.write_bytes(json.dumps({
            "version": 1, "actions": {},
            "attempts": {"asg_1:comment:1": 0}}).encode("utf-8"))
        self.assertEqual(self.store.action_attempted("asg_1:comment:1"), 0)
        self.assertEqual(self.store.action_attempted("never:seen:1"), 0)

    def test_recover_refuses_and_writes_nothing(self):
        before = self.write_bytes(b"{not json")
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.recover_outbox()
        self.assert_untouched(before)

    def test_begin_action_refuses_without_a_history_row(self):
        before = self.write_bytes(b"{not json")
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.begin_action("asg_9_wk_1:comment:1", verb="comment")
        self.assert_untouched(before)

    def test_save_refuses_to_write_over_corrupt_bytes(self):
        before = self.write_bytes(b"{not json")
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.save_outbox_state({"version": 1, "actions": {},
                                          "attempts": {}})
        self.assert_untouched(before)

    def test_save_refuses_a_malformed_value(self):
        before = self.write_bytes(json.dumps(GOOD_STATE).encode("utf-8"))
        with self.assertRaises(outbox_guard.OutboxRefused) as ctx:
            self.store.save_outbox_state({"version": 1, "actions": [],
                                          "attempts": {}})
        self.assertEqual(ctx.exception.kind, outbox_guard.CORRUPT)
        self.assertIn(str(self.path), str(ctx.exception))
        self.assert_untouched(before)

    def test_health_probe_names_the_file_and_the_reason(self):
        self.write_bytes(b"{not json")
        problem = self.store.outbox_problem()
        self.assertIn("outbox_state.json", problem)
        self.assertIn("JSONDecodeError", problem)

    def test_nothing_is_quarantined(self):
        self.write_bytes(b"{not json")
        with self.assertRaises(outbox_guard.OutboxRefused):
            self.store.load_outbox_state()
        kept = sorted(p.name for p in self.root.iterdir()
                      if p.name.startswith("outbox_state.json.corrupt"))
        self.assertEqual(kept, [], "recovery must be explicit, never automatic")


class FirstStartStillInitialises(Base):
    """A genuinely fresh root is not a fault: the first write must work."""

    def test_missing_file_is_an_empty_state(self):
        self.assertFalse(self.path.exists())
        state = self.store.load_outbox_state()
        self.assertEqual(state, {"version": 1, "actions": {}, "attempts": {}})
        self.assertEqual(self.store.outbox_problem(), "")

    def test_first_action_creates_the_file(self):
        self.store.begin_action("asg_1_wk_1:comment:1", verb="comment")
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.store.action_attempted("asg_1_wk_1:comment:1"), 1)
        self.assertEqual(self.leftovers(), [])

    def test_first_save_initialises_the_file(self):
        self.store.save_outbox_state({"version": 1, "actions": {},
                                      "attempts": {}})
        self.assertTrue(self.path.is_file())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"version": 1, "actions": {}, "attempts": {}})

    def test_a_good_state_round_trips(self):
        self.write_bytes(json.dumps(GOOD_STATE).encode("utf-8"))
        state = self.store.load_outbox_state()
        self.assertIn("asg_1_wk_1:comment:9001", state["actions"])
        self.assertEqual(self.store.outbox_problem(), "")
        self.assertEqual(self.store.action_attempted("asg_1_wk_1:comment:9001"), 1)


class StartupGuardSeparatesLockFromLoss(Base):
    """``check_migration`` must not report a lock as a corrupt copy."""

    def test_transient_at_startup_is_not_reported_as_corruption(self):
        from super_agent import store as store_mod
        (self.root / "outbox_state.json").write_text("{}", encoding="utf-8")
        real = Path.read_text
        target = str(self.root / "outbox_state.json")

        def flaky(path, *args, **kwargs):
            if str(path) == target:
                raise PermissionError(13, "denied", str(path))
            return real(path, *args, **kwargs)

        Path.read_text = flaky
        try:
            with self.assertRaises(RuntimeError) as ctx:
                store_mod.check_migration(self.root)
        finally:
            Path.read_text = real
        message = str(ctx.exception)
        self.assertIn("暂时读不到", message)
        self.assertNotIn("不是合法 JSON", message)

    def test_corrupt_at_startup_is_still_reported(self):
        from super_agent import store as store_mod
        (self.root / "outbox_state.json").write_text("{bad", encoding="utf-8")
        with self.assertRaises(RuntimeError) as ctx:
            store_mod.check_migration(self.root)
        self.assertIn("outbox_state.json", str(ctx.exception))
        self.assertIn("不是合法 JSON", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
