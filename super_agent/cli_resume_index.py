"""``resume-index``: re-verify ``index.json`` under the engine lock.

Why this command exists (#213)
------------------------------
``Store.load_index`` latches the empty skeleton for the life of the process: a
person who restored ``index.json`` by hand cannot reopen the write-back by
reading the file again, because the value in memory predates the file. The
explicit exit is :meth:`Store.reload_verified`, and until now it had no command
line entry - an operator had to run Python to reach it.

The order is the guarantee:

1. the engine lock comes first, so no round can be running while the index is
   re-verified;
2. inside the lock, ``reload_verified`` reads strictly (no skeleton fallback)
   and writes ``index.reloaded_verified`` **before** it clears the latches, so
   a failed event append leaves the store refused instead of silently writable;
3. the lock is released in ``finally``, on every path.

Exit codes: 0 verified, 4 the lock is held or unusable (no engine is started),
5 the index still cannot be verified (the main file is not touched), 2 no
``--state-dir``. Nothing here constructs an engine, so a refusal never writes
the main file.
"""
from __future__ import annotations

import sys
from pathlib import Path

from .pidlock import LockError, PidLock
from .store import IndexRefused, Store


def run(args) -> int:
    state_dir = getattr(args, "state_dir", None)
    if not state_dir:
        print("resume-index: --state-dir is required (the runtime root that "
              "holds index.json)", file=sys.stderr)
        return 2
    try:
        store = Store(Path(state_dir))
    except (RuntimeError, OSError) as exc:
        print(f"resume-index: cannot open {state_dir} "
              f"({type(exc).__name__}: {exc})", file=sys.stderr)
        return 5

    lock = PidLock(store.pid_path, argv=["super_agent", "resume-index"])
    try:
        acquired, info = lock.try_acquire()
    except (LockError, OSError) as exc:
        print(f"resume-index: engine.pid unusable ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return 4
    if not acquired:
        print(f"resume-index: refused to start - {lock.describe(info)}",
              file=sys.stderr)
        return 4

    try:
        index = store.reload_verified()
    except (IndexRefused, OSError) as exc:
        print(f"resume-index: refusing to verify {store.index_path}: {exc}",
              file=sys.stderr)
        return 5
    finally:
        lock.release()

    meta = index.get("meta") or {}
    assignments = index.get("assignments") or {}
    print(f"resume-index: verified {store.index_path}: "
          f"assignments={len(assignments)} "
          f"run_count={int(meta.get('run_count') or 0)}")
    return 0
