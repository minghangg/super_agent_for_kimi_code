"""Component host for the single-process launcher (ISS-131 E).

Why this module exists: three kinds of work share one process, and only one of
them may run inside the event loop.

* A service (the WSS) is native ``await``. Its whole job is to stay responsive,
  so waiting on it *in* the loop is correct and costs nothing.
* B (the engine round) and C (the Issue read) are **synchronous** all the way
  down: HTTP, session archive, read-back. Awaiting one in the loop blocks every
  other component for as long as the network takes - 5 s on a slow day, and the
  WSS stops answering meanwhile.

So the two rules this module enforces are:

1. **A thread component is only ever run through** :func:`asyncio.to_thread`.
   The loop is never allowed to execute it.
2. **One flight per component.** A component that is asked to run again while
   its previous run is still in flight is *not* started twice; the attempt is
   counted as ``overrun``. Two overlapping rounds would both write the cursor,
   and the second write would be built on a read the first one is still using.

Stop semantics are the third thing that must not be fudged: ``to_thread`` cannot
be cancelled, so a thread that does not finish inside its budget is **stalled**,
not stopped. Reporting ``stopped`` there would hand the next launcher a state
directory that a live thread is still writing - exactly the split brain the
single-instance lock exists to prevent.
"""
from __future__ import annotations

import asyncio
import sys

from . import engine_loop_log
from .engine_parts import round as round_mod
from .runner_parts import components as components_mod
from .runner_parts import stall as stall_mod
from .runner_parts.components import SERVICE, THREAD, Component, now

#: What a round row may carry from the engine's summary. A whitelist, not a
#: blacklist: the summary also holds the round's own detail, and the trail is
#: read by a person with no engine knowledge - it is not a second event stream.
#: ``errors``/``reason`` are deliberately absent: they hold the round's raw
#: exception text, and an exception message can carry the credential it choked
#: on. ``ok``/``fatal`` already tell the reader the round failed.
_ROUND_RESULT_KEYS = ("ok", "external_actions", "fatal")


class Runner:
    """Registry plus the one place a component is started, stopped or probed."""

    def __init__(self, *, round_source=None, loop_log_root=None,
                 clock=None) -> None:
        self._components: dict[str, Component] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._stop = asyncio.Event()
        self._running = False
        self._phase = "stopped"
        self._stalled: list[str] = []
        self._started_at = ""
        #: Where the last round's four A2 fields are read from (#137). ``None``
        #: means "this host has no engine leg", and health then publishes no
        #: round fields at all - see :func:`engine_parts.round.round_fields`.
        self._round_source = round_source
        #: One streak per critical component (#P4-1). The numbers come from
        #: :mod:`super_agent.failure_policy`, the same ones ``cli run`` uses, so
        #: the two entries cannot drift into different limits.
        from . import failure_policy as _policy
        self.policy = _policy.Policy()
        self._streaks: dict = {}
        #: The reason a critical component exhausted its budget, or ``""``.
        self.stop_reason = ""
        self.stop_error = ""
        #: The monotonic clock the stall threshold is measured against; ``None``
        #: means the real one. A test injects its own, so the elapsed time is
        #: decided by the test and not by a wall clock that can step.
        self.clock = clock
        #: Where ``engine_loop.jsonl`` goes (#208 P4-5). ``None`` means "this
        #: host keeps no loop trail", and then no file is ever touched - a unit
        #: test that builds a bare runner must not litter its cwd.
        self._loop_log_root = loop_log_root
        #: The last terminal state written to the trail, as
        #: ``(result, stalled)`` or ``None`` before the first stop. A repeat of
        #: the *same* state appends nothing - the trail would claim two stops for
        #: one run - but ``stalled -> stopped`` is a real transition (the thread
        #: came back), and dropping it would leave the trail stalled forever.
        self._loop_log_stop_state: tuple[str, tuple[str, ...]] | None = None
        #: The independent stall watchdog (#208 P4-5): started only when this
        #: host owns a loop trail and registered an engine. It observes; it never
        #: cancels the engine thread - a slow run may still finish.
        self._watchdog: asyncio.Task | None = None
        #: Engine ``runs`` values already captured. One run, one stack: a thread
        #: stuck for ten minutes must not write a row every poll.
        self._stalled_runs: set[int] = set()

    # ---------------------------------------------------------------- registry
    def register(self, name: str, body, *, kind: str = THREAD,
                 interval: float = 60.0, budget: float = 30.0,
                 enabled: bool = True, severity: str = "critical") -> Component:
        """Add a component. A duplicate name is refused, not merged.

        Merging would make ``stop`` wait on whichever body happened to be
        registered last, and the first one would keep writing.

        ``severity`` is declared here because it is a deployment fact, not a
        property of the body: ``engine``/``source`` are critical, the page and
        the reporter are optional, and the AT leg depends on whether the
        deployment enabled it (#P4-1).
        """
        key = str(name)
        if key in self._components:
            raise ValueError(f"component {key!r} already registered")
        comp = Component(key, body, kind=kind, interval=interval,
                         budget=budget, enabled=enabled, severity=severity)
        self._components[key] = comp
        return comp

    def component(self, name: str) -> Component:
        return self._components[str(name)]

    def names(self) -> list[str]:
        return list(self._components)

    # ------------------------------------------------------------------ running
    async def start(self) -> dict:
        if self._running:
            raise RuntimeError("runner already started")
        self._stop = asyncio.Event()
        self._running = True
        self._phase = "running"
        self._started_at = now()
        for name, comp in self._components.items():
            if not comp.enabled:
                continue
            if comp.kind == SERVICE:
                self._tasks[name] = asyncio.create_task(
                    comp.serve(self._stop), name=name)
            else:
                self._tasks[name] = asyncio.create_task(
                    self._thread_loop(comp), name=name)
        self._stalled_runs.clear()
        # A fresh run gets its own terminal row: the previous run's state must
        # not suppress this one's stop (#208 P4-5).
        self._loop_log_stop_state = None
        engine = self._components.get("engine")
        if engine is not None:
            # The run stamps and the watchdog's elapsed time must come from the
            # same clock (#208 P4-5); ``health()`` is never consulted for it.
            engine.clock = self._monotonic
        if (self._loop_log_root is not None and engine is not None
                and engine.enabled and engine.kind == THREAD):
            self._watchdog = asyncio.create_task(
                stall_mod.watch_engine(
                    engine, stop=self._stop, clock=self._monotonic,
                    loop_log_root=self._loop_log_root,
                    stalled_runs=self._stalled_runs, stalled=self._stalled,
                    round_source=self._round_source),
                name="engine-stall-watch")
        # One turn of the loop so a service gets to bind before start() returns.
        await asyncio.sleep(0)
        return self.health()

    async def _thread_loop(self, comp: Component) -> None:
        while not self._stop.is_set():
            await self.trigger(comp.name)
            if self._stop.is_set():
                break
            await self._sleep_until_stop(comp.interval)

    async def _sleep_until_stop(self, seconds: float, slice_s: float = 0.2) -> None:
        """Forwarder: :func:`runner_parts.components.sleep_until_stop` (P7-3)."""
        await components_mod.sleep_until_stop(self._stop, seconds)

    async def trigger(self, name: str) -> dict:
        """Run one component once, single-flight, and judge the result.

        The lock is what makes ``overrun`` countable: an attempt that finds the
        previous run in flight is recorded and refused. It must never queue -
        a queued second round would run on a cursor the first one is moving.

        A **critical** failure counts toward that component's streak; when the
        streak is exhausted the stop reason is recorded and the stop event is
        set, so the host leaves the loop and the caller persists the reason.
        An **optional** failure is left in the health row and never stops the
        host - but it still makes the aggregate ``ready`` false.
        """
        from . import failure_policy

        comp = self._components[str(name)]
        if comp.kind == SERVICE:
            return {"component": comp.name, "ran": False,
                    "reason": "service components are awaited, not triggered"}
        if comp._lock.locked():
            comp.health.overrun += 1
            return {"component": comp.name, "ran": False, "overrun": True}
        async with comp._lock:
            result = await comp.run_once()
        self._judge(comp, result, failure_policy)
        self._log_round(comp, result)
        # The run came back, so the stall it may have been reported as is over
        # (#208 P4-5) - whether it succeeded or failed. The thread's return is
        # the end of the stall; the round's own outcome is a separate fact.
        stall_mod.clear_stall(comp, result, stalled=self._stalled)
        return result

    def _log_round(self, comp: Component, result: dict) -> None:
        """Append one ``engine_loop`` row for a finished engine round.

        Written after ``run_once`` returns, so it covers a failure as well: the
        clock moved either way, and a trail that only holds successes would make
        a permanently failing loop look idle. A cancelled run never reaches
        here - its thread may still write, so it has not ended.

        The result is **reduced to a whitelist**: the engine's summary carries
        round detail and the trail is read by a person, not by the engine.
        ``OSError`` is reported on stderr and otherwise ignored - a trail that
        cannot be written must not change what the round did.
        """
        if self._loop_log_root is None or comp.name != "engine":
            return
        summary = {key: result[key] for key in _ROUND_RESULT_KEYS
                   if key in result}
        try:
            engine_loop_log.record(
                engine_loop_log.path_for(self._loop_log_root),
                round_seq=comp.health.runs, result=summary)
        except OSError as exc:
            print(f"warning: engine loop log write failed: {exc}",
                  file=sys.stderr)

    # ---------------------------------------------------------- stall watchdog
    @property
    def has_watchdog(self) -> bool:
        """Whether this host runs the stall watchdog (read-only, public)."""
        return self._watchdog is not None

    def _log_stop(self, stalled: list[str]) -> None:
        """Append the terminal row for this run; a repeat of the same state writes none.

        ``stalled -> stopped`` is a real transition: the thread that outlived its
        budget finally returned, and the trail must end ``stopped``. Two
        identical rows are not a transition and would claim two stops for one
        run, so they are dropped.
        """
        if self._loop_log_root is None:
            return
        names = tuple(stalled)
        state = ("stalled" if names else "stopped", names)
        if self._loop_log_stop_state == state:
            return
        self._loop_log_stop_state = state
        engine = self._components.get("engine")
        rounds = int(engine.health.runs) if engine is not None else 0
        try:
            engine_loop_log.stop(
                engine_loop_log.path_for(self._loop_log_root),
                round_seq=rounds, reason=self.stop_reason, stalled=list(names))
        except OSError as exc:
            print(f"warning: engine loop stop log write failed: {exc}",
                  file=sys.stderr)

    def _judge(self, comp: Component, result: dict, failure_policy) -> None:
        """Apply the failure policy to one run; never raises."""
        if comp.severity != failure_policy.CRITICAL:
            return
        streak = self._streaks.setdefault(comp.name, failure_policy.Streak(self.policy))
        # ``run_once`` already judged its own result (raise / ``errors`` /
        # ``source_fatal``) through the same module; re-reading those keys here
        # would classify the *wrapper* instead of the run.
        failed = not bool(result.get("ok", True))
        verdict = failure_policy.Verdict(
            failed=failed, fatal=bool(result.get("fatal")),
            error=str(result.get("error") or ""),
            severity=failure_policy.CRITICAL)
        if not verdict.failed:
            streak.reset()
            return
        streak.record(verdict, self._monotonic())
        if verdict.exhausted:
            self.stop_reason = verdict.reason
            self.stop_error = verdict.error
            comp.health.last_error = verdict.error
            self._stop.set()

    # ------------------------------------------------------------------- stop
    async def stop(self) -> dict:
        """Stop every component within its own budget; never claim a false stop.

        A service is cancelled (it is pure coroutine, cancellation is exact). A
        thread is **not** cancelled - ``to_thread`` has no cancellation - so the
        host waits for the in-flight run to return, and a run that outlives its
        budget marks the component ``stalled``. ``running`` then stays true on
        purpose: the thread may still write, so the state directory is still
        owned.
        """
        if not self._running:
            return self.health()
        self._phase = "stopping"
        self._stop.set()
        # The watchdog is cancelled **before** the components are waited on: a
        # deliberate stop must never write a stall row, and the watchdog cannot
        # tell a stop from a hang on its own (#208 P4-5).
        if self._watchdog is not None:
            self._watchdog.cancel()
            try:
                await self._watchdog
            except asyncio.CancelledError:
                pass
            self._watchdog = None
        stalled: list[str] = []
        for name, comp in self._components.items():
            task = self._tasks.get(name)
            if task is None:
                continue
            if comp.kind == THREAD:
                # A thread component runs ``to_thread``; cancelling the wrapper
                # would mark the task done while the OS thread keeps writing.
                # That is the false "stopped" this issue forbids, so the wrapper
                # is never cancelled - a run that outlives the budget is a stall.
                done, pending = await asyncio.wait({task}, timeout=comp.budget)
                if pending:
                    stalled.append(name)
                    comp.health.stalled = True
                    continue
            else:
                # Grace first, cancel second: a service watches the stop event
                # and runs its own cleanup (flush, release ports), so cancelling
                # on the first turn would skip exactly that.
                done, pending = await asyncio.wait({task}, timeout=comp.budget)
                if pending:
                    task.cancel()
                    done2, pending = await asyncio.wait({task}, timeout=comp.budget)
                    if pending:
                        stalled.append(name)
                        comp.health.stalled = True
                        continue
            exc = None if task.cancelled() else task.exception()
            if exc is not None:
                comp.health.last_error = f"{type(exc).__name__}: {exc}"
        self._stalled = stalled
        if stalled:
            # Deliberately not "stopped": a live thread still owns the state
            # directory, so the caller must keep the lock and report a stall.
            self._phase = "stalled"
        else:
            self._phase = "stopped"
            self._running = False
        self._log_stop(stalled)
        return self.health()

    def _monotonic(self) -> float:
        if self.clock is not None:
            return float(self.clock())
        return components_mod.mono()

    # ----------------------------------------------------------------- health
    def health(self) -> dict:
        """The aggregate snapshot ``/healthz`` publishes.

        ``round_fields`` carries the four fields A2 requires when a round is
        incomplete (#124 A2, exposed in #137): collection, consumption, the rows
        left queued, and the threads whose read failed. They come from
        :func:`super_agent.engine_parts.round.last_round_fields` reading the
        engine's own last round, so the runner **copies** them rather than
        deciding them - the round judgement stays in one place.

        Empty before the first round: "no round yet" is not "an incomplete
        round", and publishing ``False``/``[]`` there would claim one ran.

        ``last_round_at``/``round_seq`` are **copied** from the registered
        ``engine`` component: its own row records when a run ended, success or
        not. No engine component means no such fields: a host without an engine
        leg must not publish a round clock it does not have. This method is a
        pure read - calling it twice returns the same snapshot.
        """
        out = {
            "pid": __import__("os").getpid(),
            "running": bool(self._running),
            "phase": self._phase,
            "started_at": self._started_at,
            "stalled": list(self._stalled),
            "stop_reason": self.stop_reason,
            "stop_error": self.stop_error,
            "components": {name: comp.health.as_dict()
                           for name, comp in self._components.items()},
        }
        engine = self._components.get("engine")
        if engine is not None:
            # Copied, never recomputed: the engine component's own row is the
            # only place that knows when a run ended, and a round that failed
            # still moved the clock. ``round_seq`` is ``runs`` because a round is
            # one run of that component; it is 0 before the first round, which is
            # a count and not a claim that a round happened.
            out["round_seq"] = int(engine.health.runs)
            if engine.health.last_finished_at:
                out["last_round_at"] = engine.health.last_finished_at
        out.update(round_mod.last_round_fields(self._round_source))
        return out
