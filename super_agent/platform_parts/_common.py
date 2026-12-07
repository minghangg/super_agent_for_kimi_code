"""The part of the platform layer that is the same on both platforms.

Two things live here and nothing else:

* the **byte-lock retry policy** - how long to wait and how often to ask. Both
  platforms refuse a contended lock immediately instead of blocking, which is
  what makes a deadline expressible at all; the loop around that refusal has no
  platform content, so writing it twice would be two copies of one rule;
* :func:`coerce_pid` - the "is this even a pid" preamble both liveness
  implementations share before they ask the OS anything.

:mod:`_common` deliberately knows no platform: it has no ``os.name``, no
``sys.platform`` and no constants that differ between the two. Everything that
differs lives in :mod:`windows` or :mod:`linux`, and the criterion for this
module is that it would survive being copied into a third platform's tree
unchanged. If a function here starts needing a platform answer, it belongs in
those two packages instead.
"""
from __future__ import annotations

import time

#: The single byte both platforms lock. ``msvcrt`` needs a byte that exists;
#: every caller writes ``b"0"``/``b"\\0"`` into an empty file before locking.
LOCK_OFFSET = 0

#: How often a waiting caller retries. Same value in every caller since #203:
#: three copies of the retry loop is three places for the POSIX branch to drift.
POLL_S = 0.01


def coerce_pid(pid) -> int | None:
    """``pid`` as a positive ``int``, or ``None`` when it cannot be one.

    Both liveness implementations answer ``False`` for ``None``: pid 0 and
    negative pids name no process, and a string that is not a number never
    named one. Keeping the coercion here means the two packages cannot disagree
    about what counts as a pid.
    """
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def retry_until(acquire, fh, timeout: float, poll: float = POLL_S) -> None:
    """Call ``acquire(fh)`` until it stops raising or ``timeout`` expires.

    ``acquire`` is the platform's non-blocking take: ``msvcrt`` on Windows,
    ``fcntl.flock`` elsewhere. Both raise ``OSError`` when another holder has
    the lock, and neither can wait - a blocking take has no way to give up, so
    the deadline only exists because the caller loop owns the retry.

    The caller owns the exception type and its wording: each names a different
    file and raises its own ``RuntimeError`` subclass, so this re-raises the
    bare ``OSError`` from the last attempt and lets the caller wrap it.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            acquire(fh)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(poll)
