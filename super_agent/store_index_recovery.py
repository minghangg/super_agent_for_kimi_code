"""Strict re-verification of ``index.json``, the exit from the #213 latch.

``load_index`` latches the skeleton on purpose: a later good read must not
unlock the write, because the value in memory predates the file. A person who
restored the file needs one explicit, strict re-verification instead - and that
is the whole of this module. It lives apart from :mod:`super_agent.store` only
to keep that module within its size budget; the state it reads and writes is
still the ``Store`` instance handed in.

The read is strict: no skeleton fallback. A file that still cannot be read, a
missing file beside a kept ``.corrupt.*`` copy, and a non-object top level all
raise :class:`super_agent.store.IndexRefused` and leave both the file and the
latches exactly as they were. ``--accept-empty-index`` plays no part here: this
path only ever succeeds on a real, readable index.

A missing file is a fresh root **only** when the store has neither a named
fault nor a served skeleton. After either one, the file vanishing is a loss of
history, not a clean start: a missing file beside no kept copy could be a
deleted index, so it is refused like any other fault instead of unlocking the
write over it.

On success the fault history is preserved in ``events.jsonl`` as
``index.reloaded_verified``: the previous error and the kept copy names. No
configuration or credential value is recorded. The event is written **before**
the latches are cleared: if that append fails, the reload raises and the store
stays refused, rather than becoming writable with no record of why.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from . import index_guard


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(
        timespec="seconds")


def reload_verified(store, *, refused_cls, read=index_guard.read,
                    now=time.time, log_event=None) -> dict:
    """Re-read ``store.index_path`` strictly and reopen write-back if it verifies.

    ``refused_cls`` is ``Store``'s ``IndexRefused`` (imported by the caller so
    this module never imports ``store`` back). ``read``, ``now`` and
    ``log_event`` are injection points: the defaults are the real reader, the
    wall clock and ``store.log_event``. The latches (``_index_error``,
    ``_index_skeleton_served``) are cleared only after the success event lands,
    so a failed append leaves the store refused.
    """
    previous_error = store._index_error
    had_fault = bool(store._index_error or store._index_skeleton_served)
    path = store.index_path
    data, kind, error = read(path)
    if kind == index_guard.MISSING:
        problem = index_guard.kept_copy_problem(path)
        if problem:
            raise refused_cls(f"refusing to verify {path}: {problem}")
        if had_fault:
            named = previous_error or "skeleton served"
            raise refused_cls(
                f"refusing to verify {path}: it is missing after this process "
                f"already recorded a fault ({named}), so the absence is a loss "
                "of history, not a fresh root. Restore a copy or accept the "
                "empty index")
        data = index_guard.skeleton()
    elif kind:
        raise refused_cls(f"refusing to verify {path}: {error}")
    if not isinstance(data, dict):
        raise refused_cls(
            f"refusing to verify {path}: top-level is "
            f"{type(data).__name__}, not an object")
    data.setdefault("version", 1)
    data.setdefault("meta", {})
    data.setdefault("issues", {})
    data.setdefault("assignments", {})
    quarantined = {store._index_quarantined}
    quarantined.update(p.name for p in index_guard.kept_copies(path))
    emit = log_event if log_event is not None else store.log_event
    emit({"type": "index.reloaded_verified",
          "at": _iso(now()),
          "previous_error": previous_error,
          "quarantined": sorted(n for n in quarantined if n),
          "assignments": len(data["assignments"])})
    store._index_error = ""
    store._index_skeleton_served = False
    return data
