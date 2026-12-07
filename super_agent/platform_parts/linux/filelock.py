"""POSIX byte-range lock: ``fcntl.flock`` and nothing else.

``fcntl.flock(fd, LOCK_EX | LOCK_NB)`` locks the **whole file** and does not
care about the offset, unlike the Windows primitive - so the shared offset
constant is kept for the callers that write a byte into a fresh lock file, not
because this branch needs it. It refuses immediately rather than blocking.
"""
from __future__ import annotations

from .._common import LOCK_OFFSET, POLL_S, retry_until


def acquire(fh) -> None:
    """Take the exclusive, non-blocking lock on ``fh``.

    Raises ``OSError`` when another holder has it - the caller owns the deadline
    and the message.
    """
    import fcntl

    fh.seek(LOCK_OFFSET)
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def release(fh) -> None:
    """Drop the lock ``acquire`` took on ``fh``.

    Raises ``OSError`` when the OS refuses; callers decide whether that is worth
    a line or a raised error (releasing cannot corrupt what was written).
    """
    import fcntl

    fh.seek(LOCK_OFFSET)
    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def acquire_until(fh, timeout: float, *, poll: float = POLL_S) -> None:
    """Take the lock, retrying until ``timeout`` seconds have passed."""
    retry_until(acquire, fh, timeout, poll)


__all__ = ["LOCK_OFFSET", "POLL_S", "acquire", "acquire_until", "release"]
