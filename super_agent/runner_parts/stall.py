"""The engine stall watchdog (#208 P4-5), as explicit-parameter functions.

Each function reads one fact and writes one place: the clock, the trail root,
the captured run ids, the stalled names and the round source all arrive as
arguments. ``runner`` keeps the scheduling; a test can drive one poll with
exactly the state it means to exercise.

Observing only: no cancel, no reschedule, no restart. A stall row plus a stack
is what the next reader needs; stopping the thread here would lose the
half-written round and hand the state directory to a second launcher.
"""
from __future__ import annotations

import asyncio
import sys

from .. import engine_loop_log

#: How a stall reason starts, so a later round can tell "this text is a stale
#: stall" from "this text is this run's own failure" (#208 P4-5).
_REASON_PREFIX = "engine round "

#: Poll bounds. A short interval makes the threshold short, which is also what
#: makes the watchdog testable without a sleep.
_POLL_MIN = 0.05
_POLL_MAX = 1.0


def round_limit(comp) -> float:
    """How long one run may take before it is a stall: ``interval * 3``.

    The issue's number, not a new one. A short interval makes the bound
    short, which is also what makes the watchdog testable without a sleep.
    """
    return max(0.0, float(comp.interval)) * 3.0


async def watch_engine(comp, *, stop, clock, loop_log_root, stalled_runs,
                       stalled, round_source) -> None:
    """Poll the engine's current run; capture once if it overruns.

    The elapsed time is the component's own monotonic pair - set when the run
    started and when it ended - so ``health()`` is never called and a reader of
    the page cannot refresh the clock it is being judged by.
    """
    interval = max(_POLL_MIN, min(float(comp.interval), _POLL_MAX))
    while not stop.is_set():
        check_stall(comp, clock=clock, loop_log_root=loop_log_root,
                    stalled_runs=stalled_runs, stalled=stalled,
                    round_source=round_source)
        await asyncio.sleep(interval)


def check_stall(comp, *, clock, loop_log_root, stalled_runs, stalled,
                round_source) -> None:
    """One poll. Never raises; a watchdog must not take the host down."""
    if not comp.health.running:
        return
    started = comp.run_started_mono
    if started is None:
        return
    run_id = int(comp.health.runs)
    if run_id in stalled_runs:
        return
    elapsed = clock() - started
    limit = round_limit(comp)
    if elapsed <= limit:
        return
    stalled_runs.add(run_id)
    reason = (f"engine round {run_id} has not returned for {elapsed:.1f}s "
              f"(limit {limit:.1f}s = interval*3)")
    comp.health.stalled = True
    comp.health.last_error = reason
    if "engine" not in stalled:
        stalled.append("engine")
    write_stall(loop_log_root, run_id, reason)
    publish_stall(round_source, reason)


def write_stall(loop_log_root, run_id: int, reason: str) -> None:
    """One stall row plus one stack file; a write problem is a warning.

    ``stall`` reports a refused write **in the row** (``written=False`` /
    ``stack_write_error``) instead of raising, so a caller that only wraps
    the call in ``try`` would report a stall that left no evidence. Both
    shapes are checked here, and an ``OSError`` from a seam that does raise
    is still a warning - a watchdog must not take the host down.

    ``labels`` is left out: the engine run executes on a ``to_thread`` worker,
    so its ident is not known here. ``faulthandler`` still prints every
    thread with its registry name, and the stall row names the round.
    """
    if loop_log_root is None:
        return
    try:
        row = engine_loop_log.stall(
            engine_loop_log.path_for(loop_log_root),
            round_seq=run_id, phase="round", stalled=["engine"],
            reason=reason)
    except OSError as exc:
        print(f"warning: engine stall log write failed: {exc}",
              file=sys.stderr)
        return
    problem = _write_problem(row)
    if problem:
        print(f"warning: engine stall log write failed: {problem}",
              file=sys.stderr)


def _write_problem(row) -> str:
    """The reason the stall row/stack did not land, or ``""`` when it did."""
    if not isinstance(row, dict):
        return f"stall returned {type(row).__name__}, not a row"
    problems = []
    if row.get("written") is False:
        problems.append(str(row.get("write_error") or "row not written"))
    if row.get("stack_write_error"):
        problems.append(str(row["stack_write_error"]))
    return "; ".join(problems)


def publish_stall(round_source, reason: str) -> None:
    """Make the stall visible in ``health.json`` when the source can write it.

    Optional on purpose: a source without ``write_health`` is a test double,
    and the component row plus the trail still tell the story.
    """
    write = getattr(round_source, "write_health", None)
    if not callable(write):
        return
    try:
        write(error=reason, degraded=True)
    except Exception as exc:  # noqa: BLE001  the stall is already reported
        print(f"warning: engine health write failed: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr)


def clear_stall(comp, result: dict, *, stalled: list) -> None:
    """A finished run ends the stall: the row must not keep claiming one.

    Success and failure alike - a stalled thread that finally returned is no
    longer stalled, and keeping the flag would claim a live hang that is
    over. What the run *did* with that time is separate: a failure keeps its
    own ``last_error``, and only a success may drop the stall text.
    """
    comp.health.stalled = False
    if comp.name in stalled:
        stalled.remove(comp.name)
    if result.get("ok", True):
        if comp.health.last_error.startswith(_REASON_PREFIX):
            comp.health.last_error = ""
        return
    # The stale stall text must not stand in for this run's own failure; when
    # the run carries no failure text of its own, the stale text still goes -
    # a returned run is not a live stall.
    if comp.health.last_error.startswith(_REASON_PREFIX):
        comp.health.last_error = str(result.get("error") or "")
