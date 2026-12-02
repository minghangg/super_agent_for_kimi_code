"""Consecutive-failure lockout for the password form (#176 判据 3).

Why this module exists
----------------------
The page listens on loopback, but the issue names the threat it must survive —
「防局域网内穷举」 — and a password with no attempt limit is a password that a
script tries ten thousand times. Two numbers decide the behaviour: how many
consecutive failures, and how long the door stays shut.

**The thresholds are read through a callable, never stored.** ``config/
workbench_ui.json`` is documented as editable and
:class:`super_agent.workbench_ui_gate.Gate` reads it per request, so a counter
holding the values it was constructed with made the limit a snapshot while the
refusal message computed "attempts left" from the live file: 「再错 0 次将锁定」
followed by three more accepted attempts (QA cid 7357078547 P1). One readable
source — the provider — is the fix, not a second cache that is refreshed.

Only the *count* and the *deadline* are state, because those are this client's
history rather than the deployment's settings. Time comes from
``time.monotonic``: a lockout measured with the wall clock is a lockout that a
clock change can lift.
"""
from __future__ import annotations

import math
import threading
import time

#: The fallbacks a provider may leave out. Same numbers
#: :func:`super_agent.workbench_ui_auth.settings` fills, so a missing key cannot
#: make the counter and the config disagree.
DEFAULT_FAILURES = 5
DEFAULT_MINUTES = 15.0


def _fallback() -> tuple[int, float]:
    """``(failures, minutes)`` when no provider was supplied."""
    return DEFAULT_FAILURES, DEFAULT_MINUTES


class Lockout:
    """One client's consecutive failures, and the deadline they earn.

    ``thresholds`` answers ``(max_failures, lockout_minutes)`` **each time it is
    asked**, which is how an edited file takes effect without a restart. The two
    public properties read it, and :meth:`fail` / :meth:`attempts_left` use those
    properties, so the value that decides the lock and the value the message
    prints cannot drift apart.
    """

    def __init__(self, *, thresholds=None, clock=time.monotonic) -> None:
        self._thresholds = thresholds or _fallback
        self._clock = clock
        self._lock = threading.Lock()
        self._count = 0
        self._until = 0.0

    # ------------------------------------------------------------ thresholds
    def _limits(self) -> tuple[int, float]:
        """The current configured numbers, clamped to what the counter can use."""
        failures, minutes = self._thresholds()
        return (max(1, int(failures or DEFAULT_FAILURES)),
                max(1.0, float(minutes or DEFAULT_MINUTES)))

    @property
    def failures(self) -> int:
        """Consecutive failures that earn a lock, **as configured right now**."""
        return self._limits()[0]

    @property
    def minutes(self) -> float:
        """How long a lock lasts, as configured right now."""
        return self._limits()[1]

    @property
    def count(self) -> int:
        """Failures recorded since the last success. Read-only, for a caller's own
        arithmetic — the page uses :meth:`attempts_left` instead."""
        with self._lock:
            return self._count

    # -------------------------------------------------------------- decisions
    def blocked_for(self) -> float:
        """Seconds still to wait, or ``0.0`` when an attempt may proceed.

        A lock that has run out clears itself here: the next attempt after the
        window is a fresh one, and the counter that earned the lock is gone rather
        than one failure away from a second.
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

    def attempts_left(self) -> int:
        """How many more failures this client may have before the next is locked.

        Read from the same ``failures`` :meth:`fail` compares against. A message
        derived from a second copy of the threshold is exactly the disagreement
        r2 fixed.
        """
        with self._lock:
            return max(0, self._limits()[0] - self._count)

    def fail(self) -> int:
        """Record one failure; return the consecutive count **after** it."""
        with self._lock:
            self._count += 1
            failures, minutes = self._limits()
            if self._count >= failures:
                self._until = self._clock() + minutes * 60.0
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


__all__ = ["DEFAULT_FAILURES", "DEFAULT_MINUTES", "Lockout", "retry_after"]
