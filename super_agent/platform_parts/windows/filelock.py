"""Windows byte-range lock: ``msvcrt`` and nothing else.

``msvcrt.locking(..., LK_NBLCK, 1)`` locks **one byte from the current
position**, so the handle must be seeked to a byte that exists - every caller
writes ``b"0"`` into an empty file before locking. It refuses immediately
rather than blocking, which is what makes :func:`acquire_until` able to give up
at all.
"""
from __future__ import annotations

from .._common import LOCK_OFFSET, POLL_S, retry_until


def acquire(fh) -> None:
    """Take the exclusive, non-blocking lock on ``fh``.

    Raises ``OSError`` when another holder has it - the caller owns the deadline
    and the message.
    """
    import msvcrt

    fh.seek(LOCK_OFFSET)
    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)


def release(fh) -> None:
    """Drop the lock ``acquire`` took on ``fh``.

    Raises ``OSError`` when the OS refuses; callers decide whether that is worth
    a line or a raised error (releasing cannot corrupt what was written).
    """
    import msvcrt

    fh.seek(LOCK_OFFSET)
    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def acquire_until(fh, timeout: float, *, poll: float = POLL_S) -> None:
    """Take the lock, retrying until ``timeout`` seconds have passed."""
    retry_until(acquire, fh, timeout, poll)


__all__ = ["LOCK_OFFSET", "POLL_S", "acquire", "acquire_until", "release"]
