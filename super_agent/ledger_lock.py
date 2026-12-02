"""Cross-process mutex for the ledger family (``ledger.jsonl`` + archives).

Why this exists (ISS-160 QA P0-2)
----------------------------------
Splitting the ledger by month is a read-then-write sequence: look at the last
row to learn which month the file holds, decide whether the incoming row belongs
to a new one, move the file, append. Two processes that run it concurrently both
see the boundary and both move — the second one meets a file the first already
emptied, and on Windows a file another process holds open.

``session_ledger`` had this shape for the event stream; the ledger write did not,
and the symptom was ``PermissionError`` surfacing *after* ``issue_cli`` had
already posted a comment. It lives in its own module because three writers share
the ledger (the ledger CLI, the ctx gate, the workbench importer) and a copy per
writer is how one of them ends up unlocked.

The attempt is non-blocking in a bounded spin: a holder that never releases
surfaces as :class:`LedgerLockError` naming the file, not as a hang.

**Every** way of failing to take the lock is that one type -- a lock file that
cannot be opened (a directory in its place, a read-only volume) included (#172).
Before that, the open path leaked a bare ``PermissionError``: ``ledger_split``
only wrapped the lock *timeout*, so the error escaped ``issue_cli`` after the
comment had already been posted, which is the symptom this module exists to
prevent.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

#: File name, inside the ledger's own directory.
LOCK_NAME = "ledger.lock"

#: How long one process waits before giving up. A split is one copy plus one
#: append; anything past a few seconds means another writer is stuck, and
#: failing loudly beats appending into an unsplit file.
LOCK_TIMEOUT_S = 15.0
LOCK_POLL_S = 0.01


class LedgerLockError(RuntimeError):
    """The ledger write could not take its lock; nothing was written."""


class LedgerLock:
    """Exclusive lock on ``<ledger dir>/ledger.lock`` (``msvcrt``/``flock``)."""

    def __init__(self, path, timeout: float = LOCK_TIMEOUT_S):
        self.path = Path(path)
        self.timeout = timeout
        self._fh = None

    def __enter__(self):
        fh = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "a+b")
            if os.path.getsize(self.path) == 0:
                fh.write(b"0")
                fh.flush()
        except OSError as exc:
            if fh is not None:
                fh.close()
            raise LedgerLockError(
                f"台账写锁文件打不开：{self.path}（{type(exc).__name__}: {exc}）；"
                f"本次未写入") from None
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise LedgerLockError(
                        f"台账写锁被占用超过 {self.timeout}s：{self.path}") from None
                time.sleep(LOCK_POLL_S)
        self._fh = fh
        return self

    def __exit__(self, *_exc):
        fh, self._fh = self._fh, None
        if fh is None:
            return False
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError as exc:
            # Releasing is bounded work on a handle this process owns; a failure
            # here is worth a line, not an exception (#172). Raising would mask
            # the body's outcome -- including a split that already refused and
            # has a message the caller must see.
            _report(f"台账写锁释放失败：{self.path}（{type(exc).__name__}: {exc}）；"
                    f"已写入的内容不受影响")
        finally:
            fh.close()
        return False


def _report(text: str) -> None:
    """Say it on stderr: this module has no logger and must not acquire one."""
    print(f"[ledger] {text}", file=sys.stderr)
