"""``launcher stop``: ask the recorded launcher to stop, then report the outcome.

The lock is the only source of truth this module reads, and it is also the only
thing that can make a stop safe: a pid is a reusable number, so "the pid in
``engine.pid``" is not yet "the launcher". Four checks decide that, all of them
before any signal is sent - the recorded ``argv`` is exactly
``["super_agent", "launcher", "run"]``, the pid is a positive integer, the
process is provably alive (``process_state`` answers ``True``, not ``None``),
and its command line still hashes to the recorded ``cmdline_hash``. Any other
answer is a refusal: no signal, no ``engine.pid`` removal, no ``health.json``
write. A wrong guess here reaches an unrelated process.

The stop itself is one graceful signal through
:func:`platform_parts.signal_pid`, then a wait for the pid to disappear within
``wait_s``. Nothing escalates: a launcher that ignores the signal keeps running,
and this module reports it. The lock is never deleted either - a clean exit
releases its own lock, and a residual one is evidence to report, not a file for
a second process to remove.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import pidlock, platform_parts
from .pidlock import PidLock

#: The command line ``launcher run`` records for itself (``cmd_run``). Any other
#: record - an old ``cli run`` lock, a hand-written file - is not this host.
LAUNCHER_ARGV = ["super_agent", "launcher", "run"]

#: Liveness re-ask interval while waiting. Short enough that a clean stop is
#: reported within a fraction of a second; the probe itself is cached, so this
#: does not shell out per tick on Windows.
POLL_S = 0.1


def _record_pid(info: dict) -> int | None:
    """The record's pid as a positive int, or ``None`` when it is not one."""
    raw = info.get("pid")
    if isinstance(raw, bool):
        return None
    try:
        pid = int(raw)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _result(*, ok: bool, status: str, reason: str, pid: int | None = None,
            sent: bool = False, why: str = "", waited: float = 0.0,
            info: dict | None = None) -> dict:
    """The one result shape ``cmd_stop`` prints as JSON."""
    info = info or {}
    return {
        "ok": bool(ok),
        "status": status,
        "stopped": status == "stopped",
        "reason": reason,
        "pid": pid,
        "sent": bool(sent),
        "why": why,
        "waited_s": round(float(waited), 3),
        "graceful": status == "stopped",
        "lock_remaining": bool(info),
        "lock_pid": _record_pid(info) if info else None,
    }


def _refused(reason: str, pid: int | None = None, info: dict | None = None) -> dict:
    return _result(ok=False, status="refused", reason=reason, pid=pid, info=info)


def stop(state_dir, wait_s: float = 60, *, sleep=time.sleep,
         now=time.monotonic) -> dict:
    """Stop the launcher recorded in ``<state_dir>/engine.pid``; return a report.

    ``sleep`` and ``now`` are injected so the wait is testable without a real
    clock. The identity gate runs first and answers every unknown the same way:
    ``ok=False``, no signal, and the lock and health files untouched.
    """
    path = Path(state_dir) / "engine.pid"
    lock = PidLock(path)
    info = lock.read()
    if not info:
        return _refused("engine.pid absent or empty")

    if info.get("argv") != LAUNCHER_ARGV:
        return _refused(
            f"recorded argv is not the launcher: {info.get('argv')!r}", info=info)

    pid = _record_pid(info)
    if pid is None:
        return _refused(
            f"recorded pid is not a positive integer: {info.get('pid')!r}",
            info=info)

    state = pidlock.process_state(pid)
    if state is not True:
        why = "gone" if state is False else "no probe could tell"
        return _refused(f"pid {pid} is not a live process ({why})", pid, info)

    if not pidlock.matches_record(pid, str(info.get("cmdline_hash") or "")):
        return _refused(f"pid {pid} no longer runs the recorded command line",
                        pid, info)

    sent, why = platform_parts.signal_pid(pid)
    if not sent:
        # No wait after a failed delivery: the process was never asked to stop,
        # so waiting would only make the caller believe the signal did nothing.
        return _result(ok=False, status="signal-failed", reason=why, pid=pid,
                       sent=False, why=why, info=lock.read())

    started = now()
    deadline = started + max(0.0, float(wait_s))
    while pidlock.process_state(pid) is not False:
        remaining = deadline - now()
        if remaining <= 0:
            break
        sleep(min(POLL_S, remaining))
    waited = max(0.0, now() - started)
    lock_info = lock.read()

    if pidlock.process_state(pid) is not False:
        return _result(
            ok=False, status="timeout",
            reason=f"pid {pid} still running after {waited:.1f}s", pid=pid,
            sent=True, why=why, waited=waited, info=lock_info)

    if lock_info:
        reason = (f"pid {pid} exited; engine.pid remains "
                  f"(pid={lock_info.get('pid')}) - reported, not removed")
    else:
        reason = f"pid {pid} exited and released engine.pid"
    return _result(ok=True, status="stopped", reason=reason, pid=pid,
                   sent=True, why=why, waited=waited, info=lock_info)
