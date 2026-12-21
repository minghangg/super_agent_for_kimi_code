"""``fleet_cli serve``: the resident controller. Lock, renew, wait for a signal.

What it does, and what it deliberately does not
-----------------------------------------------
This is the entry the login autostart registers (``fleet_autostart``). It is a
**minimal** resident loop, because S3's controller already owns the project
lifecycle:

1. take the controller lock (``fleet_controller.pid``) - a second controller on
   one control root is refused by name (exit code 3), never run beside the first;
2. ``start_all``: adopt every healthy project process, start the rest;
3. every ``HEARTBEAT_S``: renew the lease of every **adoptable** project from the
   lease's own ``(pid, generation)``, and report the projects that are not
   adoptable instead of touching them. A lease that is not ours to renew raises
   ``LeaseError``, which is logged as a row, not retried blindly;
4. wait for ``SIGINT``/``SIGTERM``/``SIGBREAK``; on the signal, release the lock
   and leave the project processes running - they hold their own leases and are
   left alone on purpose, so the next controller adopts them (that is what makes
   a controller restart cheap).

It does **not** stop project processes on exit: the fleet's stop is
``fleet stop``, which revokes leases and signals each project. Stopping them from
a controller shutdown would turn a controller restart into a full outage.

Renewal is the controller's heartbeat. When this loop dies, no lease is renewed;
each child's own guard (``launcher_parts.lease_guard``) then retires it after one
TTL - which is the invariant "controller death must not leave orphans".
"""
from __future__ import annotations

import time

from . import fleet_lease

#: The renewal interval, matching ``fleet_lease.HEARTBEAT_S``.
HEARTBEAT_S = fleet_lease.HEARTBEAT_S

EXIT_OK = 0
EXIT_CONTROLLER_BUSY = 3


def tick(controller) -> dict:
    """One renewal round: ``{key: "renewed" | state | "error: ..."}``.

    Read ``assess`` first, renew second: a lease that is not ``adoptable`` is
    reported, never renewed. Renewing a dead or foreign lease would extend a
    claim this controller cannot honour.

    ``unknown`` is renewed too, and reported as such: the probe could not tell
    (a transient command-line read failure, measured 2026-12-14: one hiccup
    stopped every renewal and the lease guard killed both healthy children one
    TTL later). A live pid with an unverifiable identity keeps its lease; a
    truly foreign process expires normally, a truly dead controller still
    loses the child within TTL plus the guard's grace.
    """
    report: dict = {}
    for key in sorted(controller.specs):
        info = controller.assess(key)
        state = info["state"]
        lease = info.get("lease") or {}
        if state not in ("adoptable", "unknown"):
            report[key] = state
            continue
        try:
            fleet_lease.heartbeat(controller.runtime_root(key),
                                  pid=lease.get("pid"),
                                  generation=lease.get("generation"))
        except fleet_lease.LeaseError as exc:
            report[key] = f"error: {exc}"
            continue
        report[key] = "renewed" if state == "adoptable" else "renewed (probe unknown)"
    return report


def serve(controller, *, stop_event=None, sleep=time.sleep, now=time.time,
          log=None, heartbeat_s: float = HEARTBEAT_S) -> int:
    """Run the resident loop until ``stop_event`` is set.

    ``stop_event`` is injected so a test drives it; the CLI passes a
    ``threading.Event`` wired to the stop signals. Returns the exit code.
    """
    import threading

    log = log or (lambda _row: None)
    stop_event = stop_event if stop_event is not None else threading.Event()
    lock = controller.controller_lock()
    ok, info = lock.try_acquire()
    if not ok:
        print(f"fleet serve: 另一控制器持有 {lock.path.name}："
              f"{lock.describe(info)}", flush=True)
        return EXIT_CONTROLLER_BUSY
    try:
        started = controller.start_all()
        log({"type": "fleet.serve.started",
             "generation": controller.generation,
             "projects": started.get("projects")})
        while not stop_event.is_set():
            if stop_event.wait(timeout=max(0.05, float(heartbeat_s))):
                break
            report = tick(controller)
            log({"type": "fleet.serve.heartbeat", "at": now(),
                 "projects": report})
        log({"type": "fleet.serve.stopped", "generation": controller.generation})
        return EXIT_OK
    finally:
        lock.release()


__all__ = ["EXIT_CONTROLLER_BUSY", "EXIT_OK", "HEARTBEAT_S", "serve", "tick"]
