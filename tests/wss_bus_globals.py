"""Snapshot and restore the ``wss_bus`` globals an in-process self-test patches.

Why this exists
---------------
``wss_bus_parts.self_test.self_test`` is written for its own process (``python
-m super_agent.wss_bus --self-test``). It patches module-level names and restores
most of them in ``finally`` — but it restores ``wss_bus.production_state_root``,
a **function**, as ``lambda: <saved value>``. After one in-process run,
``production_state_root()`` answers a deleted temp dir instead of
``_production_root()``.

That is not a product bug: the body is never meant to run twice in one process.
It is a cross-test leak. The symptom is subtle — ``current_state_root()``
compares ``PATHS.root`` against ``production_state_root()``, so a stale lambda
makes an *isolated* run look like production (or the reverse), and the guardian
writes its dedup state into the "production" root a test just built. The victim
is ``test_wss_bus.TestIsolationPenetration``: its mtime assertion catches the
write, and it fails only in a combined run where a self-test ran first.

What this module guarantees
---------------------------
* :func:`capture` records the globals a test may touch.
* :func:`restore` puts them back, binding ``production_state_root`` to the real
  function captured at import. Restoring a leaked lambda would carry the leak
  forward, so the pristine function wins over whatever was captured.
* :data:`PRISTINE_PRODUCTION_ROOT` lets a ``setUp`` reset defensively, so a leak
  from a *different* file's test cannot poison this one either.
"""
from __future__ import annotations

from dataclasses import replace

from super_agent import wss_bus as wb

#: The real ``production_state_root`` function, captured before any test runs.
#: Test modules are imported at collection time, before the first test body, so
#: this is never a leaked lambda. The ``__name__`` check makes a broken import
#: order loud instead of silently recording the leak as "pristine".
PRISTINE_PRODUCTION_ROOT = wb.production_state_root
if getattr(PRISTINE_PRODUCTION_ROOT, "__name__", "") != "production_state_root":
    raise RuntimeError(
        "tests/wss_bus_globals imported after a self-test leak: "
        f"production_state_root is {PRISTINE_PRODUCTION_ROOT!r}. "
        "Import this module at test-module import time, not inside a test.")

#: Module-level globals the self-test reassigns.
_GLOBALS = ("PATHS", "PORT")


def capture() -> dict:
    """Record the state a test may change, so :func:`restore` can undo it."""
    return {
        "globals": {name: getattr(wb, name) for name in _GLOBALS},
        "last_announce": dict(wb.LAST_ANNOUNCE),
        "config": replace(wb.DEFAULT_CONFIG),
        "state": dict(wb.STATE.__dict__),
    }


def restore(snap: dict) -> None:
    """Undo a self-test run: globals, config, bus state, and the patched function."""
    for name, value in snap["globals"].items():
        setattr(wb, name, value)
    wb.LAST_ANNOUNCE.clear()
    wb.LAST_ANNOUNCE.update(snap["last_announce"])
    wb.DEFAULT_CONFIG = snap["config"]
    wb.STATE.__dict__.clear()
    wb.STATE.__dict__.update(snap["state"])
    # Always the real function: a captured lambda may itself be the leak.
    wb.production_state_root = PRISTINE_PRODUCTION_ROOT
