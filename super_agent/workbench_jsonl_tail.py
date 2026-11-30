"""Byte-bounded tail reads over one rotated JSONL stream (#153 F2/F3).

Why this module exists
----------------------
The audit pages read two append-only logs, and both are far larger than what a
page shows: on the live workbench ``events.jsonl`` is 249 KB with two rotations
of 1.8 MB and 2.4 MB behind it, and ``ledger.jsonl`` is 1.4 MB. 硬判据 2 of #153
forbids loading them whole, so the read is bounded twice — at most ``limit`` rows
and at most ``max_bytes`` read **from the end** of each segment.

**Why not :func:`super_agent.engine_parts.probes.tail_events`.** That helper is
the engine's hot path: it returns rows and nothing else, it reads one file, and
it cannot walk to ``.1``/``.2``. 判据 2 and 判据 3 together need the opposite
report — how many bytes were read, how many lines did not parse, whether the byte
cap (rather than the live data) ended the scan — because a page that silently
drops a torn line looks complete while disagreeing with the file. So the reader
here is the one that carries counts, and both pages share it instead of each
opening its own file handle.

**A mid-file read starts with a fragment.** Seeking into the middle of a file
lands inside a line almost every time; that fragment is not a corrupt row and must
not be counted as one, so it is dropped before parsing, and the fact that it was
dropped is reported as ``head_partial``.

Nothing here writes, and nothing here resolves a path on its own: the candidate
directories come from :func:`super_agent.workbench_ui_config.runtime_dirs`, the
same order the health snapshot and the ledger use.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_ui_config
from .session_events import segments as _segments

#: How much of one stream the reader may touch. 1 MiB is roughly 4 000 event rows
#: and 5 000 ledger rows on the live deployment — an order of magnitude above the
#: 100 rows a page prints, and small enough that a refresh costs milliseconds.
MAX_BYTES = 1 << 20

#: How many rows one scan keeps before filtering. A filter that matched nothing in
#: 100 rows would otherwise print 「没有匹配」 beside a log full of matches.
MAX_SCAN_ROWS = 2000


def locate(root, doc: dict, cfg, name: str) -> tuple[Path, list[Path]]:
    """``(base, segments)`` for ``name``, newest segment first; ``("", [])`` if none.

    ``runtime_dirs`` is consulted rather than a hard-coded ``data/``: the document
    may declare its runtime elsewhere, and ``state/`` is the pre-migration root.
    The **base** path is returned even when only a rotation exists, so a page can
    name the file it read without pretending the live one is there.
    """
    for directory in workbench_ui_config.runtime_dirs(root, doc, cfg):
        base = Path(directory) / name
        found = _segments(base)
        if found:
            return base, found
    return Path(""), []


def read_tail(segments: list[Path], *, limit: int,
              max_bytes: int = MAX_BYTES) -> dict:
    """The newest ``limit`` rows, reading at most ``max_bytes`` from the ends.

    Returns ``{rows, read_bytes, scanned, bad_lines, head_partial, capped}``:

    * ``rows`` — parsed objects, **newest first** within each segment's own file
      order reversed, segments walked from the live file to the oldest rotation;
    * ``read_bytes`` — what was actually read; a page that prints this can show
      that a 2.4 MB rotation was not loaded whole;
    * ``bad_lines`` — lines that did not parse, counted rather than hidden;
    * ``head_partial`` — the fragment dropped at the start of a mid-file read;
    * ``capped`` — the byte budget, not the data, ended the scan.

    A row that is not a JSON object is counted in ``bad_lines``: this file holds
    objects only, and letting an array through would put a shape the page cannot
    render into its table.
    """
    state = {"rows": [], "read_bytes": 0, "scanned": 0, "bad_lines": 0,
             "head_partial": 0, "capped": False}
    for segment in segments:
        if not _room(state, len(state["rows"]), limit, max_bytes):
            break
        _scan(segment, state, limit, max_bytes)
    state["rows"] = state["rows"][:limit]
    return state


def _room(state: dict, have: int, limit: int, max_bytes: int) -> bool:
    """Whether another segment may be read; records the budget as the cause."""
    if have >= limit:
        return False
    if state["read_bytes"] >= int(max_bytes):
        state["capped"] = True
        return False
    return True


def _scan(segment: Path, state: dict, limit: int, max_bytes: int) -> None:
    """Append one segment's newest rows to ``state``, up to both bounds."""
    budget = int(max_bytes) - state["read_bytes"]
    if budget <= 0:
        state["capped"] = True
        return
    size = _size(segment)
    if size <= 0:
        return
    start = max(0, size - budget)
    chunk = _read_end(segment, start)
    state["read_bytes"] += size - start
    lines = chunk.split("\n")
    if start > 0:
        lines = lines[1:]
        state["head_partial"] += 1
    for raw in reversed(lines):
        if len(state["rows"]) >= limit:
            break
        text = raw.strip()
        if not text:
            continue
        state["scanned"] += 1
        row = _parse(text)
        if row is None:
            state["bad_lines"] += 1
            continue
        state["rows"].append(row)
    if state["read_bytes"] >= int(max_bytes):
        state["capped"] = True


def _parse(text: str) -> dict | None:
    """One line as a JSON object, or ``None`` — an array is not a row here."""
    try:
        row = json.loads(text)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _size(path: Path) -> int:
    """Bytes in ``path``, or ``0`` when it vanished between listing and reading.

    A rotation removed by the writer is not a page fault: the stream simply has
    less history this second, and the same answer arrives on the next refresh.
    """
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _read_end(path: Path, start: int) -> str:
    """Everything from byte ``start`` to the end, decoded leniently.

    ``errors="replace"`` matches :mod:`probes` and :mod:`workbench_ledger_io`:
    the live ledger holds one undecodable byte run (measured), and failing the
    whole tail on it would hide every newer row behind the bad one. The damaged
    line then fails ``json.loads`` and is counted in ``bad_lines``.
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(start)
            raw = handle.read()
    except OSError:
        return ""
    return raw.decode("utf-8", "replace")


__all__ = ["MAX_BYTES", "MAX_SCAN_ROWS", "locate", "read_tail"]
