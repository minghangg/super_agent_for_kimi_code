"""Public-context tests for outbox recovery and startup ordering."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import startup_recovery as recovery

NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self):
        self.events = []
        self.calls = []

    def recover_outbox(self):
        self.calls.append("recover")
        return {"replayable": [1], "reconcile": [2, 3], "moved_to_uncertain": [3]}

    def log_event(self, row):
        self.events.append(row)


class Projects:
    def __init__(self, calls, error=None):
        self.calls = calls
        self.error = error

    def poll(self):
        self.calls.append("poll")
        if self.error:
            raise self.error


def recovered():
    return {"replayable": [], "reconcile": [], "moved_to_uncertain": []}


class Recover(unittest.TestCase):
    def test_poll_precedes_recovery_and_marks_it_complete(self):
        store = Store()
        calls = []
        marked = []
        result = recovery.recover(recovery.RecoveryContext(
            store=store, projects=Projects(calls), now=lambda: NOW,
            mark_recovered=lambda: marked.append(True)))
        self.assertEqual(calls, ["poll"])
        self.assertEqual(store.calls, ["recover"])
        self.assertEqual(marked, [True])
        self.assertEqual(result["replayable"], [1])
        self.assertEqual(store.events[0]["type"], "outbox.recovered")
        self.assertEqual(store.events[0]["reconcile"], 2)

    def test_allowlist_poll_failure_is_logged_not_raised(self):
        store = Store()
        calls = []
        recovery.recover(recovery.RecoveryContext(
            store=store, projects=Projects(calls, OSError("socket")),
            now=lambda: NOW, mark_recovered=lambda: None))
        self.assertEqual(store.calls, ["recover"])
        self.assertEqual([row["type"] for row in store.events],
                         ["allowlist.error", "outbox.recovered"])


class Startup(unittest.TestCase):
    def test_success_runs_the_three_steps_in_order(self):
        store = Store()
        calls = []
        ctx = recovery.StartupContext(
            store=store, now=lambda: NOW,
            recover=lambda: calls.append("recover") or recovered(),
            replay_prepared=lambda: calls.append("replay") or [{"id": 1}],
            reconcile_uncertain=lambda probe: calls.append(("reconcile", probe)) or [
                {"outcome": "waiting_person"}, {"outcome": "done"}],
            write_health=lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("healthy startup wrote a failure")))
        result = recovery.startup(ctx, probe="remote")
        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["recover", "replay", ("reconcile", "remote")])
        self.assertEqual(store.events[0]["waiting_person"], 1)
        self.assertEqual(store.events[0]["reconciled"], ["waiting_person", "done"])

    def test_failure_is_reported_and_writes_startup_failed_health(self):
        store = Store()
        health = []
        ctx = recovery.StartupContext(
            store=store, now=lambda: NOW,
            recover=lambda: recovered(),
            replay_prepared=lambda: (_ for _ in ()).throw(OSError("disk")),
            reconcile_uncertain=lambda probe: [],
            write_health=lambda **kwargs: health.append(kwargs))
        result = recovery.startup(ctx)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "OSError: disk")
        self.assertEqual(store.events[0]["type"], "outbox.recovery_failed")
        self.assertEqual(health[0]["phase"], "startup-failed")
        self.assertFalse(health[0]["running"])
        self.assertTrue(health[0]["degraded"])


if __name__ == "__main__":
    unittest.main()
