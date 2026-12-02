"""Consecutive-failure lockout for the password form (#176 判据 3).

Why this module exists
----------------------
The page listens on loopback, but the issue names the threat it must survive —
「防局域网内穷举」 — and a password with no attempt limit is a password that a
script tries ten thousand times. Two numbers decide the behaviour: how many
consecutive failures, and how long the door stays shut.

Kept in memory on purpose: a counter that persisted would have to be another file
under the workbench, and the operator who restarts the page is already someone
with local access, which is the access a lockout defends against. The trade-off
is stated here rather than discovered later.

Time comes from ``time.monotonic`` because a lockout measured with the wall clock
is a lockout that a clock change can lift.
"""
from __future__ import annotations

import math
import threading
import time


class Lockout:
    """One client's consecutive failures, and the deadline they earn.

    ``failures`` and ``minutes`` are the two configurable numbers; both come from
    the deployment's document, so the refusal message, the page and this class
    read the same values.
    """

    def __init__(self, *, failures: int, minutes: float,
                 clock=time.monotonic) -> None:
        self.failures = max(1, int(failures))
        self.minutes = max(1.0, float(minutes))
        self._clock = clock
        self._lock = threading.Lock()
        self._count = 0
        self._until = 0.0

    def blocked_for(self) -> float:
        """Seconds still to wait, or ``0.0`` when an attempt may proceed.

        A lock that has run out clears itself here: the next attempt after the
        window is a fresh one, and the counter that earned the lock is gone
        rather than one failure away from a second.
        """
        with self._lock:
            now = self._clock()
            if not self._until:
                return 0.0
            if now < self._until:
                return self._until - now
            self._until = 0.0
            self._count = 0
            return 0.0

    def fail(self) -> int:
        """Record one failure; return the consecutive count **after** it."""
        with self._lock:
            self._count += 1
            if self._count >= self.failures:
                self._until = self._clock() + self.minutes * 60.0
            return self._count

    def clear(self) -> None:
        """A successful login forgives the earlier failures."""
        with self._lock:
            self._count = 0
            self._until = 0.0


def retry_after(seconds: float) -> int:
    """``seconds`` as the integer a ``Retry-After`` header carries (never 0).

    A header of ``0`` reads as "you may retry now", which is the opposite of what
    a lock is saying, so a sub-second remainder is reported as one second.
    """
    return max(1, math.ceil(seconds))


__all__ = ["Lockout", "retry_after"]
