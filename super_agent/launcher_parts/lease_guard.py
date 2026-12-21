"""Exit a headless project process when its lease stops being renewed (P5-2).

Why this exists
---------------
The fleet invariant is "the controller must not die unnoticed". Today a child
that outlives its controller is caught only by the **next** controller reading
``expired`` and stopping it first (S3). If no controller ever comes back, the
child is an orphan, and nothing in the process says so.

This module is the child's own half: a small poller that reads *its own*
project's lease (``<runtime_root>/fleet_lease.json``) and asks the launcher to
stop through the ordinary stop path when the lease says so - the same path
``SIGTERM``/``CTRL_BREAK_EVENT`` takes, so ``running=false`` is written, the
engine.pid lock is released, and the exit is a clean stop rather than a kill.

What "says so" means, and why
-----------------------------
* **revoked** - a stop was asked for; stop now.
* **expired** - ``fleet_lease.expired`` says the heartbeat is older than the
  lease's TTL. The guard does **not** stop on the first expiry: it stops only
  after the lease has stayed expired past a grace window (default
  :data:`DEFAULT_EXPIRED_GRACE_FACTOR` × TTL). One TTL is a heartbeat
  deadline, not a death warrant - a controller restart, or one transient
  probe failure making the controller skip a renewal (measured 2026-12-14:
  both healthy children were killed this way), must not take down a healthy
  child. The orphan case the card removes is unchanged: a truly dead
  controller never renews, so the child still stops, just after
  ``TTL + grace`` instead of ``TTL``. Same judgement, same
  ``fleet_lease.expired`` call - only the action waits for persistence.
* **unreadable** - the file exists but cannot be parsed. After
  :data:`DEFAULT_FAILURES` consecutive failures the guard treats it exactly like
  expired. Justification: ``fleet_lease.expired`` already answers "expired" for
  an unusable stamp ("an unusable stamp is not a fresh one"), and the child's
  obligation under the invariant is to not run unmonitored. A permanent JSON
  fault is indistinguishable from a dead controller, so continuing would be the
  orphan case the card removes. A *transient* read fault (one or two polls) is
  tolerated - the retry budget exists for that.
* **missing** - before the guard is armed, a missing lease means "this process
  was not started by a fleet controller" (legacy single-project run, a hand
  start), and the guard disables itself: zero behaviour change. After the guard
  has seen a lease once, a vanished lease means the controller dropped its claim
  while the child kept running; the guard waits one TTL from the last sighting
  and then stops (the same "no supervisor" answer).

The guard never crashes the host: every poll is wrapped, a failure is logged as
an event row, and the poller is cancelled with the runner on a normal stop. It
also never removes the lease - only the controller writes leases.
"""
from __future__ import annotations

import asyncio
import json
import time

from .. import fleet_lease

#: Poll interval. Two orders of magnitude below the 90 s default TTL, so a dead
#: controller is noticed within ~20 s of the lease expiring without a busy loop.
DEFAULT_INTERVAL_S = 20.0

#: Consecutive unreadable polls before the guard acts like "expired".
DEFAULT_FAILURES = 3

#: How long a fresh process waits for its controller to publish the lease. S3's
#: controller writes it after the child writes ``engine.pid``, which it allows
#: ``START_TIMEOUT_S`` (30 s) for; one extra interval covers the write itself.
DEFAULT_GRACE_S = 60.0

#: How many TTLs an expired lease may sit unrenewed before the guard stops the
#: child. One TTL answers "the controller missed a beat"; this factor answers
#: "the controller is gone" while surviving controller restarts and transient
#: probe failures that pause renewal for a round or two.
DEFAULT_EXPIRED_GRACE_FACTOR = 3

#: Verdicts :meth:`LeaseGuard.check` can return.
CONTINUE = "continue"
STOP = "stop"
DISABLED = "disabled"


def _lease_record(path):
    """``(record, problem)``: a parsed lease, or why it could not be read.

    ``problem`` is non-empty only when the file exists and is unusable; a
    missing file answers ``({}, "")`` and the caller decides what absence means.
    Reading it directly (rather than through ``fleet_lease.read``) is deliberate:
    that helper folds "corrupt" into "absent", and this guard must tell the two
    apart - one disables the guard, the other is a monitored process in trouble.
    """
    if not path.is_file():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, f"lease 顶层是 {type(data).__name__}"
    return data, ""


class LeaseGuard:
    """One project process's own lease poller.

    ``request_stop(reason)`` is the launcher's stop seam (it sets the same
    ``asyncio.Event`` the signal handlers set). ``read``/``now``/``sleep`` are
    injected so a test drives the loop without a clock or a thread.
    """

    def __init__(self, runtime_root, request_stop, *, interval_s: float = DEFAULT_INTERVAL_S,
                 ttl_s: float | None = None, grace_s: float = DEFAULT_GRACE_S,
                 expired_grace_s: float | None = None,
                 failures: int = DEFAULT_FAILURES, now=time.time, sleep=None,
                 read=None, log=None) -> None:
        self.runtime_root = runtime_root
        self._request_stop = request_stop
        self.interval_s = max(0.01, float(interval_s))
        self.ttl_s = ttl_s
        self.grace_s = max(0.0, float(grace_s))
        self.expired_grace_s = (None if expired_grace_s is None
                                else max(0.0, float(expired_grace_s)))
        self.failures_allowed = max(1, int(failures))
        self._now = now
        self._sleep = sleep or asyncio.sleep
        self._read = read or (lambda: _lease_record(fleet_lease.lease_path(runtime_root)))
        self._log = log or (lambda _row: None)
        self._started = float(now())
        self._last_seen: float | None = None
        self._failures = 0
        self._expired_since: float | None = None
        self.enabled = True
        self.verdict = CONTINUE
        self.reason = ""

    # ------------------------------------------------------------------ state
    def check(self, *, now: float | None = None) -> tuple[str, str]:
        """One poll, no I/O beyond the injected read. Pure decision.

        Returns ``(verdict, reason)`` with ``verdict`` one of :data:`CONTINUE`,
        :data:`STOP`, :data:`DISABLED`. Never raises: a bad read becomes a
        counted failure.
        """
        moment = float(self._now() if now is None else now)
        try:
            record, problem = self._read()
        except Exception as exc:            # noqa: BLE001  a poller must not crash
            record, problem = {}, f"{type(exc).__name__}: {exc}"
        if problem:
            return self._failure(moment, problem)
        if not record:
            return self._absent(moment)
        self._failures = 0
        self._last_seen = moment
        if record.get("revoked"):
            return self._decide(STOP, f"lease 已撤销（{record.get('revoked_reason') or 'stopped'}）")
        if fleet_lease.expired(record, now=moment, ttl_s=self.ttl_s):
            return self._expired(moment, record)
        self._expired_since = None
        return CONTINUE, ""

    def _grace_seconds(self) -> float:
        if self.expired_grace_s is not None:
            return self.expired_grace_s
        ttl = float(self.ttl_s if self.ttl_s is not None
                    else fleet_lease.DEFAULT_TTL_S)
        return DEFAULT_EXPIRED_GRACE_FACTOR * ttl

    def _expired(self, moment: float, record: dict) -> tuple[str, str]:
        """Expired leases stop only after the grace window has elapsed.

        The first sighting opens the window and keeps the child alive; the
        stop is reserved for an expiry that *persists*. The controller's own
        restart, or a transient probe failure that pauses renewal, both fit
        inside the window and no longer kill healthy children.
        """
        if self._expired_since is None:
            self._expired_since = moment
            self._log({"type": "launcher.lease_guard", "result": "expired",
                       "reason": (f"lease 超过 TTL 未续期（ts={record.get('ts')}），"
                                  f"宽限 {self._grace_seconds():.0f}s 内不自停"),
                       "grace_s": self._grace_seconds()})
            return CONTINUE, ""
        grace = self._grace_seconds()
        if moment - self._expired_since >= grace:
            return self._decide(
                STOP, (f"lease 超过 TTL 未续期且持续 {grace:.0f}s"
                       f"（ts={record.get('ts')}）"))
        return CONTINUE, ""

    def _failure(self, moment: float, problem: str) -> tuple[str, str]:
        self._failures += 1
        if self._failures >= self.failures_allowed:
            return self._decide(
                STOP, f"lease 连续 {self._failures} 次读不出（{problem}）；按过期处理")
        self._log({"type": "launcher.lease_guard",
                   "result": "read_failed", "attempt": self._failures,
                   "error": problem})
        return CONTINUE, problem

    def _absent(self, moment: float) -> tuple[str, str]:
        if self._last_seen is None:
            if moment - self._started >= self.grace_s:
                self.enabled = False
                self._log({"type": "launcher.lease_guard", "result": "disabled",
                           "reason": "没有 fleet lease，按非 fleet 启动处理"})
                return DISABLED, "没有 fleet lease"
            return CONTINUE, ""
        ttl = float(self.ttl_s if self.ttl_s is not None
                    else fleet_lease.DEFAULT_TTL_S)
        if moment - self._last_seen > ttl:
            return self._decide(
                STOP, f"lease 消失超过 TTL（last seen {self._last_seen:.0f}）")
        return CONTINUE, ""

    def _decide(self, verdict: str, reason: str) -> tuple[str, str]:
        self.verdict = verdict
        self.reason = reason if verdict == STOP else ""
        return verdict, reason

    # ------------------------------------------------------------------ loop
    async def run(self) -> None:
        """Poll until a verdict fires, then request the ordinary stop.

        ``DISABLED`` ends the loop quietly; ``STOP`` requests the stop and also
        ends it - the launcher is already shutting down. A normal stop cancels
        this coroutine, so no extra bookkeeping is needed here.
        """
        while True:
            verdict, reason = self.check()
            if verdict == STOP:
                self._log({"type": "launcher.lease_guard", "result": "stop",
                           "reason": reason})
                try:
                    self._request_stop(reason)
                except Exception as exc:      # noqa: BLE001  never crash the host
                    self._log({"type": "launcher.lease_guard",
                               "result": "request_failed",
                               "error": f"{type(exc).__name__}: {exc}"})
                return
            if verdict == DISABLED:
                return
            await self._sleep(self.interval_s)


def arm(rn, stop):
    """The task for this runner's guard, or ``None`` when it has none.

    ``cmd_run`` attaches ``lease_guard_factory``/``lease_guard_store`` only in
    headless mode, so a non-headless runner answers ``None`` here and the
    launcher's serve path is unchanged.
    """
    factory = getattr(rn, "lease_guard_factory", None)
    if factory is None:
        return None
    return factory(getattr(rn, "lease_guard_store", None), stop,
                   log=getattr(rn, "lease_guard_log", None)
                   or (lambda _row: None))


async def disarm(task) -> None:
    """Cancel the guard and wait for it; a no-op when there was none."""
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def install(store, stop, *, log) -> object:
    """Arm the poller on this loop's ``stop`` event; returns the task.

    The guard calls ``stop.set()`` - byte for byte what the signal handlers do -
    so shutdown is the host's ordinary one: components stop within their
    budgets, ``health.json`` goes to ``running=false``, and the engine.pid lock
    is released. A killed process leaves that lock behind, which is the
    difference between "self-retired" and "orphan".

    The runtime root is ``store.root``: S2/S3 put the lease there
    (``<control>/projects/<key>/runtime``).
    """
    guard = LeaseGuard(store.root, lambda reason: stop.set(), log=log)

    async def body() -> None:
        try:
            await guard.run()
        except asyncio.CancelledError:
            raise
        except Exception as exc:            # noqa: BLE001  never kill the host
            log({"type": "launcher.lease_guard", "result": "crashed",
                 "error": f"{type(exc).__name__}: {exc}"})

    return asyncio.create_task(body(), name="lease-guard")


__all__ = [
    "CONTINUE",
    "DEFAULT_EXPIRED_GRACE_FACTOR",
    "DEFAULT_FAILURES",
    "DEFAULT_GRACE_S",
    "DEFAULT_INTERVAL_S",
    "DISABLED",
    "STOP",
    "LeaseGuard",
]
