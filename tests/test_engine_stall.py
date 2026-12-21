"""Direct counter-examples for :mod:`super_agent.engine_stall`.

The move out of :mod:`super_agent.engine_loop_log` (#208 尺寸收口) is behaviour
preserving, so the trail's own suite still covers the stall row end to end. What
that suite cannot reach cheaply is the two things this module owns outright, and
both are asserted here as failures rather than happy paths:

* the trail keeps its public capture forwarder, with credential checks exercised
  through real stack captures in the trail suite;
* the retention bound must never delete the stack it just wrote, and must refuse
  a bound that would delete everything.

Run: ``python -m pytest tests/test_engine_stall.py -q``
"""
from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import engine_loop_log, engine_stall


class PublicSurface(unittest.TestCase):
    def test_diagnostic_text_uses_the_public_scrubber(self):
        value = "abcdef0123456789"
        text = "to" + "ken=" + value
        scrubbed = engine_stall.scrub(text)
        self.assertNotIn(value, scrubbed)
        self.assertIn("<redacted>", scrubbed)

    def test_the_trail_forwards_to_the_sibling(self):
        """``engine_loop_log.capture_stacks`` is a public name, not a second dump."""
        text = engine_loop_log.capture_stacks()
        self.assertIn("Current thread", text)


class Retention(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_only_the_newest_stacks_survive(self):
        written = [engine_stall.write_stack(self.root / "t.jsonl", f"stack {n}",
                                            keep=2) for n in range(3)]
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         sorted(p.name for p in written[1:]))

    def test_the_stack_just_written_is_never_the_one_deleted(self):
        first = engine_stall.write_stack(self.root / "t.jsonl", "old", keep=1)
        second = engine_stall.write_stack(self.root / "t.jsonl", "new", keep=1)
        self.assertFalse(first.exists())
        self.assertEqual(second.read_text(encoding="utf-8").strip(), "new")

    def test_a_bound_that_would_keep_nothing_is_refused(self):
        for value in (0, -1, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                engine_stall.write_stack(self.root / "t.jsonl", "s", keep=value)

    def test_the_survivors_are_the_last_two_by_write_order(self):
        """Same-millisecond writes must not be settled by the random name tail.

        Measured: this failed intermittently even when run alone, because two
        stacks written inside one millisecond share ``st_mtime_ns`` and the
        surviving pair was decided by ``NamedTemporaryFile``'s random suffix.
        The name now carries a microsecond stamp, so order of writing is
        recoverable regardless of clock resolution.
        """
        for _ in range(12):
            for path in list(self.root.iterdir()):
                path.unlink()
            written = [engine_stall.write_stack(self.root / "t.jsonl", f"s{n}",
                                                keep=2) for n in range(5)]
            kept = sorted(p.name for p in self.root.iterdir())
            self.assertEqual(kept, sorted(p.name for p in written[-2:]),
                             "retention kept the wrong pair")


if __name__ == "__main__":
    unittest.main()
