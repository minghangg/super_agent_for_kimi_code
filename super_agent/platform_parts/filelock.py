"""One byte-range OS lock, expressed once for both platforms.

Four modules used to carry the same eight-line ``msvcrt``/``fcntl`` fork
verbatim (``ledger_lock``, ``session_ledger``, ``session_map_store``,
``decide_watch``). Keeping four copies means four places to get the POSIX
branch right, and #201 is exactly about POSIX being right - so the fork lives
here and the callers become one-line calls.

The two primitives are **not** drop-in equivalents, and the difference is why
the timeout/busy handling stays with the caller:

* ``msvcrt.locking(..., LK_NBLCK, 1)`` locks **one byte from the current
  position**, so the handle must be seeked to a byte that exists;
* ``fcntl.flock(fd, LOCK_EX | LOCK_NB)`` locks the **whole file** and does not
  care about the offset.

Both refuse immediately rather than block, so a caller that wants a deadline
spins on ``OSError`` - that loop is its own policy (poll interval, message,
exception type) and is not folded in here.
"""
from __future__ import annotations

from .detect import is_windows

#: The single byte both platforms lock. ``msvcrt`` needs a byte that exists;
#: every caller writes ``b"0"``/``b"\\0"`` into an empty file before locking.
LOCK_OFFSET = 0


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
