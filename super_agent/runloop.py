"""The resident round loop: ``cli run`` calls this, and only this, in a loop.

Why this module exists (ISS-131 仲裁 cid 7178844797): ``cli.py`` was over the
300-line line and the only honest way to bring it down was to move a real
subject out. "Run one round, repeat, stop cleanly" is that subject: it owns the
failure counter, the heartbeat, the stop reason and the exit code, and it needs
nothing from the command layer except the engine and the store.

Two behaviours are load-bearing and easy to lose in a move:

**A clean stop must not look like a crash.** The pid lock is about to go, so the
health snapshot is flipped to ``running=false``. A killed process never reaches
that line and leaves ``running=true`` - which is exactly what ``doctor`` reports.

**Heartbeat every round, unconditionally.** "Nothing changed, skip the write"
makes a live loop look stalled on the next patrol.

**A hung round must leave evidence.** ``engine.run_once`` is synchronous, so a
round that never returns freezes this loop with no heartbeat and no trail. One
daemon watchdog polls the round's own monotonic stamp and, past
``interval * 3``, writes the stall row, the stack and the health note
(#208 P4-5). It observes only: the round thread is never cancelled, and a
deliberate stop cancels the watchdog **before** the stop row is written.
"""
from __future__ import annotations

import sys
import threading
import time

from . import engine_loop_log, failure_policy, stopcontrol
from .engine_parts import fault_report as fault_report_mod
from .engine_parts import stop_notice as stop_notice_mod
from .runner_parts import components as components_mod
from .runner_parts import stall as stall_mod

#: The numbers live in :mod:`super_agent.failure_policy` (#P4-1) so the launcher
#: reads the same ones. Re-exported: ``cli`` and ``cli_parser`` import them here.
DEFAULT_MAX_FAILURES = failure_policy.DEFAULT_MAX_FAILURES
FAIL_BUDGET_S = failure_policy.FAIL_BUDGET_S

#: Sleep granularity, so a stop request lands within ~0.2 s.
WAIT_SLICE = 0.2


def now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _over_budget(started: str, current: str) -> bool:
    """Has one failure streak outlived the budget? (Legacy shim, kept for callers.)

    The live decision is :class:`failure_policy.Streak`, which takes a monotonic
    clock. This reads two ISO stamps for the callers and tests that still pass
    them; an unparseable stamp answers ``False`` so a clock we cannot read never
    invents a stop.
    """
    if not started:
        return False
    from datetime import datetime
    try:
        first = datetime.fromisoformat(started)
        latest = datetime.fromisoformat(current)
    except ValueError:
        return False
    return (latest - first).total_seconds() >= FAIL_BUDGET_S


def wait(stop_event: threading.Event, seconds: float, sleep=None) -> None:
    """Wait ``seconds``, releasing early on a stop — never a clock-driven poll loop.

    Two callers with two meanings for the injected clock, both legitimate:

    * **"do not wait"** — ``tests/test_iss208_runloop_stall.py`` passes
      ``lambda _s: None`` so a 30-second interval costs nothing. Slicing this
      into 150 calls turned "skip it" into "spend it", and a round long enough
      to look stalled wrote the stall row it must never write.
    * **"simulate the wait"** — ``tests/test_run_loop.py`` asserts the clock is
      called in pieces of at most 0.2 s that sum to the interval, because that
      is how a real stop lands within one slice.

    The clock declares which it is through ``piecewise``: a clock that asks to
    be sliced gets slices (bounded by ``WAIT_SLICE`` and the remaining time),
    everything else — including no clock at all — gets one wait on the event.
    """
    if stop_event.is_set():
        return
    total = max(0.0, float(seconds))
    if sleep is None:
        stop_event.wait(total)
        return
    if getattr(sleep, "piecewise", False):
        remaining = total
        while remaining > 0 and not stop_event.is_set():
            chunk = min(remaining, WAIT_SLICE)
            sleep(chunk)
            remaining -= chunk
        return
    sleep(total)


def _watch_round(comp, stop_watchdog: threading.Event, *,
                 loop_log_root, round_source: object, interval: float,
                 stalled_runs: set, stalled: list) -> None:
    """One daemon watchdog: poll the round's own monotonic stamp.

    ``check_stall`` is the whole judgement - threshold, one-capture-per-run,
    row, stack and health note - and it reads only ``comp``'s public surface.
    The clock is ``time.monotonic``, the same source the round's start stamp
    uses, so the elapsed time is real and not a wall clock that can step.
    """
    poll = max(0.05, min(float(interval), 1.0))
    while not stop_watchdog.is_set():
        stall_mod.check_stall(
            comp, clock=time.monotonic, loop_log_root=loop_log_root,
            stalled_runs=stalled_runs, stalled=stalled,
            round_source=round_source)
        if stop_watchdog.wait(poll):
            break


def run_loop(engine, store, *, interval: float = 60.0,
             max_failures: int = DEFAULT_MAX_FAILURES, max_rounds: int = 0,
             stop_event: threading.Event | None = None,
             sleep=time.sleep, now=now) -> dict:
    """Run ``engine.run_once()`` until stopped.

    A round counts as failed when it raises or when it reports errors; a clean
    round resets the counter. Every round overwrites the heartbeat with the
    latest ``{ts, round, ok, external_actions}``. ``stop_event`` (set by a
    signal or by a test) ends the loop with exit code 0 after the round in
    flight; ``max_failures`` consecutive failures end it with exit code 1.

    A round that outlives ``interval * 3`` is a stall (#208 P4-5): one daemon
    watchdog writes the stall row, the stack and the health note while the
    round is still blocked. It is cancelled **before** the stop row, so a
    deliberate stop never claims a stall; the threshold, the failure budget
    and the exit code are unchanged.
    """
    stop = stop_event if stop_event is not None else threading.Event()
    interval = float(interval)
    comp = components_mod.Component("engine", engine.run_once, interval=interval)
    loop_log_root = getattr(store, "root", None)
    stop_watchdog = threading.Event()
    stalled: list[str] = []
    stalled_runs: set[int] = set()
    watchdog: threading.Thread | None = None
    # A zero limit would report every round as stalled the moment it starts,
    # which is not a hang. The threshold itself stays ``interval * 3``.
    if loop_log_root is not None and stall_mod.round_limit(comp) > 0:
        watchdog = threading.Thread(
            target=_watch_round, name="engine-stall-watch", daemon=True,
            args=(comp, stop_watchdog), kwargs={
                "loop_log_root": loop_log_root, "round_source": engine,
                "interval": interval, "stalled_runs": stalled_runs,
                "stalled": stalled})
        watchdog.start()
    max_failures = max(1, int(max_failures))
    streak = failure_policy.Streak(
        policy=failure_policy.Policy(max_failures=max_failures,
                                     budget_s=FAIL_BUDGET_S))
    rounds = 0
    reason = "max_rounds"
    err = ""
    external = int(store.load_counters().get("external_actions") or 0)

    while max_rounds <= 0 or rounds < max_rounds:
        if stop.is_set():
            reason = "signal"
            break
        rounds += 1
        summary: dict = {}
        err, trace = "", ""
        verdict = failure_policy.Verdict()
        # The round's own row, kept truthful around a body that is synchronous
        # to the bottom: ``running`` is what the watchdog reads to know a round
        # is in flight, and ``runs`` is the id a capture is made once for.
        comp.health.running = True
        comp.health.runs = rounds
        comp.run_started_mono = time.monotonic()
        try:
            summary = engine.run_once()
        except KeyboardInterrupt:            # no handler installed (embedded use)
            rounds -= 1
            stop.set()
            reason = "signal"
            break
        except Exception as exc:             # noqa: BLE001  a bad round is not fatal
            # One judgement, shared with the launcher: a raise, ``errors`` and
            # ``source_fatal`` are the same three answers there (#P4-1).
            verdict = failure_policy.classify(summary, error=exc)
            err = verdict.error
            # The reason, not the symptom: a crash is recorded with its frames
            # so the next reader does not have to reproduce it (2026-11-28).
            trace = fault_report_mod.describe(exc, frames=8)
        else:
            verdict = failure_policy.classify(summary)
            err = verdict.error
        finally:
            # Every exit from the body ends the run: a returned round is not a
            # live stall, and the watchdog must stop measuring it.
            comp.health.running = False
        ok = not verdict.failed
        # A returned round ends the stall - success or failure alike. A failure
        # keeps its own reason; the stale stall text never stands in for it.
        stall_mod.clear_stall(comp, {"ok": ok, "error": err},
                              stalled=stalled)

        external = int(store.load_counters().get("external_actions") or 0)
        try:
            store.save_heartbeat({"ts": now(), "round": rounds, "ok": ok,
                                  "external_actions": external})
        except OSError as exc:
            print(f"warning: heartbeat write failed: {exc}", file=sys.stderr)
        try:
            engine_loop_log.record(
                engine_loop_log.path_for(store.root), round_seq=rounds,
                result={"ok": ok, "external_actions": external})
        except OSError as exc:
            print(f"warning: engine loop log write failed: {exc}", file=sys.stderr)

        if ok:
            streak.reset()
            print(f"round={rounds} ok={summary.get('mode')} "
                  f"issues={summary.get('issues', 0)} "
                  f"new_comments={summary.get('comments_new', 0)} "
                  f"processed={summary.get('processed', 0)} "
                  f"external_actions={external}", flush=True)
        else:
            streak.record(verdict, time.monotonic())
            store.log_event({"type": "run.failed", "at": now(), "round": rounds,
                             "error": err, "trace": trace})
            print(f"round={rounds} failed ({streak.consecutive}/{max_failures}): {err}",
                  file=sys.stderr, flush=True)
            if trace:
                print(trace, file=sys.stderr, flush=True)

        # A fault the engine cannot retry its way out of ends the run now: the
        # loop's failure counter exists for transient trouble, and using it for
        # a 401 would turn one loud error into three quiet ones. This sits
        # **after** the round's bookkeeping on purpose - a run that stops for a
        # fatal must not print ``consecutive_failures=0``, which reads as "no
        # failure happened" in the one line an operator sees first.
        if verdict.fatal:
            store.log_event({"type": "run.fatal", "at": now(), "round": rounds,
                             "error": err, "trace": trace})
            reason = failure_policy.FATAL
            break
        if verdict.exhausted:
            reason = verdict.reason or failure_policy.MAX_FAILURES
            break

        if max_rounds > 0 and rounds >= max_rounds:
            break

        try:
            wait(stop, interval, sleep)
        except KeyboardInterrupt:
            stop.set()
            reason = "signal"
            break
        if stop.is_set():
            reason = "signal"
            break

    exit_code = 1 if failure_policy.is_failed(reason) else 0
    # Stop the watchdog **before** the terminal writes: a deliberate stop must
    # never produce a stall row, and the watchdog cannot tell a stop from a
    # hang on its own (#208 P4-5). ``join`` is bounded by one poll.
    stop_watchdog.set()
    if watchdog is not None:
        watchdog.join(timeout=max(0.05, min(interval, 1.0)) + 0.5)
    if failure_policy.is_failed(reason):
        # A stop that nobody hears is not fail-loud, it is fail-quiet: the
        # process is gone and only health.json knows why. One injection, on the
        # leg the consumer already watches, before the final record is written.
        stop_notice_mod.notice(engine, store, reason=reason, error=err, now=now)
    store.log_event({"type": "run.stopped", "at": now(), "reason": reason,
                     "rounds": rounds, "external_actions": external})
    # A clean stop must not look like a crash: the pid lock is about to go, so
    # flip the health snapshot to running=false. A killed process never gets
    # here and leaves running=true, which is exactly what doctor reports.
    write_health = getattr(engine, "write_health", None)
    if callable(write_health):
        # A stop caused by a failure names it: ``health.json`` is what the next
        # person opens first, and "running=false" alone says nothing about why.
        last_error = err if failure_policy.is_failed(reason) else ""
        try:
            write_health(running=False, error=last_error,
                         degraded=bool(last_error))
        except OSError as exc:
            print(f"warning: health write failed: {exc}", file=sys.stderr)
    try:
        engine_loop_log.stop(engine_loop_log.path_for(store.root),
                             round_seq=rounds, reason=reason)
    except OSError as exc:
        print(f"warning: engine loop stop log write failed: {exc}", file=sys.stderr)
    stopcontrol.flush_state(store)
    return {"rounds": rounds, "consecutive_failures": streak.consecutive,
            "external_actions": external, "reason": reason,
            "exit_code": exit_code, "error": err}
