"""One byte-range OS lock, expressed once for both platforms.

Four modules used to carry the same eight-line ``msvcrt``/``fcntl`` fork
verbatim (``ledger_lock``, ``session_ledger``, ``session_map_store``,
``decide_watch``). Keeping four copies means four places to get the POSIX
branch right, and #201 is exactly about POSIX being right - so the fork lives
here and the callers become one-line calls.

The two primitives are **not** drop-in equivalents:

* ``msvcrt.locking(..., LK_NBLCK, 1)`` locks **one byte from the current
  position**, so the handle must be seeked to a byte that exists;
* ``fcntl.flock(fd, LOCK_EX | LOCK_NB)`` locks the **whole file** and does not
  care about the offset.

Both refuse immediately rather than block. That is what makes a deadline
expressible at all, so :func:`acquire_until` owns the retry loop (#203): it was
three copies before -- ``ledger_lock``, ``session_ledger``, ``session_map_store``
-- which is three places for the POSIX branch to drift. The *wording* of the
timeout stays with each caller, because it names a different file and raises its
own error type.
"""
from __future__ import annotations

import time

from .detect import is_windows

#: The single byte both platforms lock. ``msvcrt`` needs a byte that exists;
#: every caller writes ``b"0"``/``b"\\0"`` into an empty file before locking.
LOCK_OFFSET = 0

#: How often a waiting caller retries. Same value in every caller since #203:
#: three copies of the retry loop is three places for the POSIX branch to drift.
POLL_S = 0.01


def acquire(fh) -> None:
    """Take the exclusive, non-blocking lock on ``fh``.

    Raises ``OSError`` when another holder has it - the caller owns the deadline
    and the message.
    """
    fh.seek(LOCK_OFFSET)
    if is_windows():
        import msvcrt

        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def release(fh) -> None:
    """Drop the lock ``acquire`` took on ``fh``.

    Raises ``OSError`` when the OS refuses; callers decide whether that is worth
    a line or a raised error (releasing cannot corrupt what was written).
    """
    fh.seek(LOCK_OFFSET)
    if is_windows():
        import msvcrt

        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def acquire_until(fh, timeout: float, *, poll: float = POLL_S) -> None:
    """Take the lock, retrying until ``timeout`` seconds have passed.

    The caller owns the exception type and the message -- that wording is its
    own :class:`RuntimeError` subclass, and the two callers say different things
    about which file they mean. So this raises the bare ``OSError`` from the
    last attempt, and the caller wraps it.

    Both platforms refuse immediately instead of blocking, which is what makes a
    deadline expressible at all: a blocking ``flock``/``LK_LOCK`` has no way to
    give up.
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
