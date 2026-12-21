"""Derived row counters for the rotating JSONL streams (P7-1).

Why this exists
---------------
Every append used to answer "how many data rows does this segment hold?" by
opening the file and JSON-parsing every line. Three writers and one rotator do
that on **every** row, so writing N rows into a 10 000-row segment cost roughly
N x 10 000 parses — the quadratic the P7-1 card names.

This module keeps that answer beside the segment as a small metadata file,
guarded by the **same** file lock the writers already take. Three rules make it
safe:

**It is derived, never authoritative.** Delete the file and the next append
recounts from disk; no fact exists only here. A counter that disagreed with the
file would silently mis-rotate, so the file records the segment's byte size
alongside its data-row count: a size mismatch means "somebody wrote without
us", and the answer is a recount, not a guess.

**Markers are not data rows.** A rotated segment starts with one marker line.
Counting it would rotate one row early on every restart — the same defect #160
fixed by counting data rows from the file.

**It can be rebuilt from the files.** :func:`recount` is a pure function of the
segment, and :func:`read_count` falls back to it whenever the metadata is
missing, stale or unreadable. A crash between "append" and "save count" costs
one recount and never a wrong answer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

#: Suffix of the counter file. Kept beside the segment so one directory holds
#: everything about one stream and no global registry is needed.
COUNTER_SUFFIX = ".rows"

#: Row-count metadata schema. A future shape must bump this, not guess.
SCHEMA_VERSION = 1


def counter_path(path) -> Path:
    """Where the derived count for ``path`` lives."""
    path = Path(path)
    return path.with_name(path.name + COUNTER_SUFFIX)


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def recount(path) -> int:
    """Count data rows in ``path`` from disk; markers excluded.

    The fallback, and the rebuild path. Imports the line predicate from
    :mod:`super_agent.log_rotate` so "what is a marker" has exactly one answer.
    """
    from . import log_rotate

    return log_rotate.data_rows(path)


def read_count(path) -> int:
    """Data rows in ``path``, from metadata when it still matches the file.

    A missing, unreadable, differently-shaped or **stale** metadata file means
    ``recount``. Stale is decided by byte size: the metadata records the size it
    was written at, and any size change means this process cannot know what the
    count is without looking.
    """
    path = Path(path)
    meta = counter_path(path)
    size = _size(path)
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return recount(path)
    if not isinstance(data, dict):
        return recount(path)
    if data.get("schema_version") != SCHEMA_VERSION:
        return recount(path)
    if int(data.get("bytes") or -1) != size:
        return recount(path)
    rows = data.get("rows")
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
        return recount(path)
    return rows


def save_count(path, rows: int) -> None:
    """Record ``rows`` for ``path`` at its current size.

    Best effort on purpose: the counter is an optimisation, so a volume that
    refuses the write costs a recount next time and must never fail the append
    that already succeeded. The atomic rename keeps a half-written file from
    being read as a smaller count.
    """
    path = Path(path)
    meta = counter_path(path)
    payload = {"schema_version": SCHEMA_VERSION, "rows": int(rows),
               "bytes": _size(path), "segment": path.name}
    tmp = meta.with_name(meta.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, sort_keys=True) + "\n",
                       encoding="utf-8", newline="\n")
        os.replace(tmp, meta)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def forget(path) -> None:
    """Drop the counter; the next read recounts. Used after a rotation."""
    try:
        counter_path(path).unlink()
    except OSError:
        pass
