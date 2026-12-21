"""One registered component and its health row (ISS-131).

Why separate from ``runner``: this half is data plus two run shapes and touches
no loop, no event and no task. ``runner`` owns the scheduling - start,
single-flight, budgeted stop - and that is the half that needs the loop.

The two run shapes are the whole point of the split:

* :meth:`Component.run_once` puts a **synchronous** body on ``asyncio.to_thread``.
  Never call a body directly from the loop: B and C are synchronous to the
  bottom (HTTP, archive, read-back), so an inline call freezes every other
  component for as long as the network takes.
* :meth:`Component.serve` awaits a **service** body and keeps its health row
  truthful while it runs. A service holds the loop for its whole lifetime, so
  ``run_once`` never sees it - which is how its row used to read
  ``started=false, runs=0`` while the WSS was up and serving (ISS-131 QA P1-3).
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

SERVICE = "service"
THREAD = "thread"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def mono() -> float:
    """The monotonic clock one run is measured on (#208 P4-5).

    One function, not ``time.monotonic`` at each call site: the run's start
    stamp and the watchdog's elapsed time must come from the same source, or a
    test that moves the clock would move only one of the two.
    """
    return time.monotonic()


@dataclass
class ComponentHealth:
    """One component's row in the aggregate. Never the component's own health.

    A component that writes business health (the engine's ``health.json``, the
    WSS's ``/healthz``) keeps doing so; this row only answers "did the host
    start it, when did it last succeed, is it stuck".
    """

    name: str
    kind: str
    budget: float
    enabled: bool = True
    #: ``critical`` or ``optional``, declared at registration (#P4-1). Published
    #: so a health reader can tell "off on purpose" from "failed and degraded".
    severity: str = "critical"
    running: bool = False
    started: bool = False
    last_started_at: str = ""
    last_success_at: str = ""
    #: When the last run **ended**, whatever the outcome. A thread writes it in
    #: ``finally``; a service when its body returns, raises or is cancelled.
    #: Deliberately separate from ``last_success_at``: a failed round still moved
    #: the clock, and "the loop is alive but every round fails" must be readable
    #: without claiming a success.
    last_finished_at: str = ""
    last_error: str = ""
    overrun: int = 0
    stalled: bool = False
    runs: int = 0
    #: The recipient override only a leg that resolves one carries (the
    #: ``decide_watch`` leg today). Absent - not empty - for every other row:
    #: ``""`` would read as "no recipient", which is a different and false story.
    supervisor: str = ""
    #: Why this leg's ``supervisor_notice`` heartbeat is unregistered, or ``""``.
    #: Present only on a row that carries one (#138), for the same reason as
    #: ``supervisor``: the leg stays healthy, so this cannot go in ``last_error``,
    #: yet the missing heartbeat must not be silent.
    heartbeat_problem: str = ""
    #: Why this leg's three session paths fell back to the engine root, or ``""``.
    #: Present only when the fallback happened (#139 P0-1). Same rule again: the
    #: leg still assembles and runs, so ``last_error`` would report a failure that
    #: did not occur - but a leg scanning a ledger nobody writes is exactly the
    #: silence #139 was filed for, so it cannot be dropped either.
    session_problem: str = ""
    #: Why this leg's configuration/auth root is unavailable or guessed, or ``""``.
    #: Same rule as the two above and for the same reason (#194 QA P0-1): the leg
    #: is healthy, so ``last_error`` must stay empty, yet "the page cannot read
    #: this deployment" is exactly the silence that must not happen.
    config_problem: str = ""

    def as_dict(self) -> dict:
        row = {"enabled": bool(self.enabled), "running": bool(self.running),
               "kind": self.kind, "budget": float(self.budget),
               "severity": self.severity,
               "started": bool(self.started),
               "last_started_at": self.last_started_at,
               "last_success_at": self.last_success_at,
               "last_finished_at": self.last_finished_at,
               "last_error": self.last_error, "overrun": int(self.overrun),
               "stalled": bool(self.stalled), "runs": int(self.runs)}
        if self.supervisor:
            row["supervisor"] = self.supervisor
        if self.heartbeat_problem:
            row["heartbeat_problem"] = self.heartbeat_problem
        if self.session_problem:
            row["session_problem"] = self.session_problem
        if self.config_problem:
            row["config_problem"] = self.config_problem
        return row


class Component:
    """One registered unit of work.

    ``kind="service"``: ``body(stop_event)`` is awaited once and cancelled on
    stop - the WSS shape. ``kind="thread"``: ``body()`` is synchronous and is
    re-run every ``interval`` seconds inside ``to_thread`` - the engine shape.
    """

    def __init__(self, name: str, body, *, kind: str = THREAD,
                 interval: float = 60.0, budget: float = 30.0,
                 enabled: bool = True, severity: str = "critical") -> None:
        if kind not in (SERVICE, THREAD):
            raise ValueError(f"component kind must be {SERVICE!r} or {THREAD!r}")
        if severity not in ("critical", "optional"):
            raise ValueError(f"severity must be 'critical' or 'optional', "
                             f"not {severity!r}")
        self.name = str(name)
        self.body = body
        self.interval = max(0.0, float(interval))
        #: Declared at registration (#P4-1). ``critical`` failures count toward
        #: the stop budget; ``optional`` ones are recorded in the aggregate
        #: health and make ``ready`` false without stopping the host.
        self.severity = str(severity)
        self.health = ComponentHealth(name=self.name, kind=kind, budget=float(budget),
                                      enabled=bool(enabled), severity=self.severity)
        self._lock = asyncio.Lock()
        #: When the current (or last) run started on the **monotonic** clock
        #: (#208 P4-5). Deliberately not in ``ComponentHealth``: the health row
        #: is published to the page, and a raw monotonic number means nothing
        #: outside this process. The stall watchdog is the only reader - it must
        #: measure a real elapsed time, not a wall clock that can step. The end
        #: of a run needs no stamp: a returned run is no longer in flight.
        self.run_started_mono: float | None = None
        #: The clock that stamp comes from. Replaced by the host with its own
        #: monotonic reading at start, so a test that moves the clock moves the
        #: stamp **and** the watchdog's reading together.
        self.clock = mono

    @property
    def kind(self) -> str:
        return self.health.kind

    @property
    def budget(self) -> float:
        return float(self.health.budget)

    @property
    def enabled(self) -> bool:
        return self.health.enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self.health.enabled = bool(value)

    async def run_once(self) -> dict:
        """One run in a worker thread; the body's summary is **kept**.

        A synchronous body may return a dict (the engine's round does). That
        summary is the only place ``errors`` and ``source_fatal`` appear, so
        dropping it here - the old ``{"ok": True}`` - made the host unable to
        tell a clean round from one that reported a fault, and the failure
        policy had nothing to judge (#P4-1).

        The returned dict always carries ``component``, ``ran``, ``ok``,
        ``severity`` and ``error``; a body's own keys are merged in unchanged.
        """
        from .. import failure_policy

        h = self.health
        self._begin_run()
        summary = None
        exc: BaseException | None = None
        cancelled = False
        try:
            summary = await asyncio.to_thread(self.body)
        except asyncio.CancelledError:
            # The OS thread keeps running after the wrapper is cancelled, so the
            # run has **not** ended: recording it here would claim a finish the
            # host cannot see (the same reason a stalled thread stays ``running``).
            cancelled = True
            raise
        except Exception as caught:  # noqa: BLE001  one bad run is a health row
            exc = caught
            self._fail_run(caught)
        finally:
            h.running = False
            if not cancelled:
                self._mark_finished()
        verdict = failure_policy.classify(summary if isinstance(summary, dict) else None,
                                          error=exc, severity=self.severity)
        if verdict.failed:
            if not h.last_error:
                h.last_error = verdict.error
        else:
            h.last_success_at = now()
            h.last_error = ""
        out = dict(summary) if isinstance(summary, dict) else {}
        out.update({"component": self.name, "ran": True, "ok": not verdict.failed,
                    "severity": self.severity, "error": verdict.error,
                    "fatal": verdict.fatal})
        return out

    async def serve(self, stop_event: asyncio.Event) -> None:
        """Run a SERVICE body and keep its health row truthful while it runs.

        A service owns the loop for its whole lifetime, so ``run_once`` never
        sees it - which is how its row used to read ``started=false, runs=0``
        while the WSS was up and serving. The row is written **around** the
        body: ``running=true`` from entry, ``last_success_at`` when it returns
        normally, ``last_error`` when it raises. A crash therefore shows up in
        the health line at the moment it happens, not only after ``stop()``.
        """
        h = self.health
        self._begin_run()
        try:
            await self.body(stop_event)
        except asyncio.CancelledError:
            h.running = False
            self._mark_finished()
            raise
        except Exception as exc:  # noqa: BLE001  a crashed service is a health row
            self._fail_run(exc)
            self._mark_finished()
            raise
        else:
            h.running = False
            h.last_success_at = now()
            h.last_error = ""
            self._mark_finished()

    def _begin_run(self) -> None:
        self.health.running = True
        self.health.started = True
        self.health.last_started_at = now()
        self.health.runs += 1
        self.run_started_mono = self.clock()

    def _mark_finished(self) -> None:
        """Record the end of a run. Not a success: the outcome is separate."""
        self.health.last_finished_at = now()

    def _fail_run(self, exc: BaseException) -> None:
        self.health.running = False
        self.health.last_error = f"{type(exc).__name__}: {exc}"

async def sleep_until_stop(stop, seconds: float) -> None:
    """Wait ``seconds``, or return the moment ``stop`` is set (P7-3).

    One ``wait_for`` on the event: the slice loop this replaces woke every idle
    component every 0.2 s to ask a question the event already answers.
    """
    import asyncio

    try:
        await asyncio.wait_for(stop.wait(), timeout=max(0.0, float(seconds)))
    except asyncio.TimeoutError:
        return
