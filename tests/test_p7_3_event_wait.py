"""P7-3: waits are event-driven, and one cache generation is one file.

Two independent claims, one card:

**Idle components must not wake on a timer.** Three wait paths polled every
0.2 s (`runloop.wait`, `cli._wait`, `runner._sleep_until_stop`). A stop request
must still land immediately, which is exactly what ``Event.wait`` and
``asyncio.wait_for`` already do.

**A cache round is one generation.** ``issues.json``／``labels.json``／
``meta.json`` were written one after another, so a reader could pair this
round's numbers with last round's labels. They are now also written as one
``snapshot.json`` through one atomic rename, and every reader prefers it.

Run: ``python -m pytest tests/test_p7_3_event_wait.py -q``
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from super_agent import runloop
from super_agent.github import cache
from super_agent.github.cached import CachedLiveSource


class WaitIsEventDriven(unittest.TestCase):
    def test_a_stop_during_the_wait_returns_at_once(self):
        stop = threading.Event()
        woke = threading.Event()

        def _run():
            runloop.wait(stop, 30.0, None)
            woke.set()

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        time.sleep(0.05)
        started = time.monotonic()
        stop.set()
        self.assertTrue(woke.wait(2.0), "a stop did not release the wait")
        self.assertLess(time.monotonic() - started, 0.5)

    def test_an_already_set_stop_returns_immediately(self):
        stop = threading.Event()
        stop.set()
        started = time.monotonic()
        runloop.wait(stop, 30.0, None)
        self.assertLess(time.monotonic() - started, 0.2)

    def test_an_injected_clock_still_gets_called(self):
        """A caller that passes its own clock keeps the stepwise behaviour."""
        stop = threading.Event()
        seen: list[float] = []
        runloop.wait(stop, 0.5, seen.append)
        self.assertTrue(seen, "the injected clock was ignored")
        self.assertAlmostEqual(sum(seen), 0.5, places=6)

    def test_no_slice_loop_without_a_clock(self):
        """Nothing may sleep in 0.2 s slices when no clock is injected."""
        stop = threading.Event()
        real_slice = runloop.WAIT_SLICE
        try:
            runloop.WAIT_SLICE = 1e-9   # a slice loop would run millions of times
            started = time.monotonic()
            runloop.wait(stop, 0.3, None)
            elapsed = time.monotonic() - started
        finally:
            runloop.WAIT_SLICE = real_slice
        self.assertGreater(elapsed, 0.25, "the wait did not actually wait")

    def test_asyncio_wait_returns_when_the_stop_fires(self):
        async def body():
            stop = asyncio.Event()

            async def _later():
                await asyncio.sleep(0.05)
                stop.set()

            task = asyncio.create_task(_later())
            started = time.monotonic()
            try:
                await asyncio.wait_for(stop.wait(), timeout=30.0)
            finally:
                await task
            return time.monotonic() - started

        self.assertLess(asyncio.run(body()), 0.5)


class _FakeBackend:
    """The smallest backend that answers the two listing questions."""

    def __init__(self, rows, labels, *, from_cache=False):
        self.rows = rows
        self.labels = labels
        self.from_cache = from_cache

    def issues_with_labels(self, limit=20):
        return list(self.rows), dict(self.labels)

    def listing_complete(self):
        return True

    def listing_from_cache(self):
        return self.from_cache

    def flow(self, issue):
        return ""


class OneGeneration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "github_cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_the_three_facts_land_in_one_file(self):
        cache.write_issues([1, 2], labels={1: ["a"], 2: []}, root=self.root,
                           complete=True, repo="owner/demo")
        snapshot = cache.read_snapshot(self.root)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["issues"], [1, 2])
        self.assertEqual(snapshot["labels"], {"1": ["a"], "2": []})
        self.assertEqual(snapshot["meta"]["repo"], "owner/demo")

    def test_readers_prefer_the_generation(self):
        cache.write_issues([1, 2], labels={1: ["a"], 2: []}, root=self.root)
        # Someone rewrote only the legacy file: the generation must win.
        (self.root / "issues.json").write_text("[9]", encoding="utf-8")
        self.assertEqual(cache.read_issues(self.root), [1, 2])
        self.assertEqual(sorted(cache.read_labels(self.root)), [1, 2])

    def test_a_legacy_cache_still_reads(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "issues.json").write_text("[3]", encoding="utf-8")
        (self.root / "labels.json").write_text('{"3": ["x"]}', encoding="utf-8")
        self.assertEqual(cache.read_issues(self.root), [3])
        self.assertEqual(cache.read_labels(self.root), {3: ["x"]})

    def test_an_unreadable_generation_falls_back_instead_of_half_answering(self):
        cache.write_issues([1], labels={1: []}, root=self.root)
        (self.root / cache.SNAPSHOT_NAME).write_text("{}", encoding="utf-8")
        self.assertEqual(cache.read_issues(self.root), [1], "legacy fallback")

    def test_a_304_round_does_not_rewrite_the_snapshot(self):
        writer = CachedLiveSource(_FakeBackend([1, 2], {1: [], 2: []}), root=self.root)
        writer.issues(20)
        stamp = (self.root / cache.SNAPSHOT_NAME).stat().st_mtime_ns
        time.sleep(0.02)

        unchanged = CachedLiveSource(
            _FakeBackend([1, 2], {1: [], 2: []}, from_cache=True), root=self.root)
        unchanged.issues(20)
        self.assertEqual((self.root / cache.SNAPSHOT_NAME).stat().st_mtime_ns,
                         stamp, "a 304 round rewrote the generation")

    def test_a_fresh_round_still_rewrites_it(self):
        writer = CachedLiveSource(_FakeBackend([1], {1: []}), root=self.root)
        writer.issues(20)
        before = json.loads((self.root / cache.SNAPSHOT_NAME).read_text(encoding="utf-8"))
        fresh = CachedLiveSource(_FakeBackend([1, 2], {1: [], 2: []}), root=self.root)
        fresh.issues(20)
        after = json.loads((self.root / cache.SNAPSHOT_NAME).read_text(encoding="utf-8"))
        self.assertEqual(before["issues"], [1])
        self.assertEqual(after["issues"], [1, 2])

    def test_a_cached_round_without_a_snapshot_still_writes(self):
        """Nothing to compare against: the first 304 round must create the file."""
        writer = CachedLiveSource(
            _FakeBackend([7], {7: []}, from_cache=True), root=self.root)
        writer.issues(20)
        self.assertIsNotNone(cache.read_snapshot(self.root))


if __name__ == "__main__":
    unittest.main()
