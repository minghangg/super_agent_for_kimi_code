"""Byte-bounded tail reads over one rotated JSONL stream (#153 F2/F3).

Why this module exists
----------------------
The audit pages read two append-only logs, and both are far larger than what a
page shows: on the live workbench ``events.jsonl`` is 249 KB with two rotations
of 1.8 MB and 2.4 MB behind it, and ``ledger.jsonl`` is 1.4 MB. 硬判据 2 of #153
forbids loading them whole, so the read is bounded twice — at most ``limit`` rows
and at most ``max_bytes`` read **from the end** of each segment.

**Failure is a value, not a silence** (QA 7292045188 P0). The first version had
two ``except OSError`` arms that returned ``0`` and ``""``, so an unreadable file
arrived at the page as 「文件是空的」 — ``found=True``, ``code=""``,
``read_bytes=60`` — while nothing had been read at all. ``fail_loud.md`` §2.3 is
exactly this shape: an ``except`` that returns an empty collection makes "nothing
there" and "could not look" indistinguishable. So:

* ``_size`` and ``_read_end`` **raise**; no arm swallows a read failure;
* :func:`read_tail` collects each segment's failure into ``errors`` and counts
  only bytes that ``read()`` actually returned;
* a segment that **vanished** between listing and reading is not an error — the
  writer rotates files underneath this reader, and that race is expected — so
  ``FileNotFoundError`` is reported separately as ``vanished``.

**A mid-file read may or may not start mid-line** (QA 7292045188 P1-4). The
first version dropped ``lines[0]`` whenever ``start > 0``, which lost a whole
record when the budget happened to land exactly on a line start — and told the
reader 「首行是半行」, a reason that was false. The byte *before* ``start``
decides it, and that byte is one ``seek`` away.

Nothing here writes, and nothing here resolves a path on its own: the candidate
directories come from :func:`super_agent.workbench_ui_config.runtime_dirs`, the
same order the health snapshot and the ledger use.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_ui_config


def _segments(base):
    """分段（含台账月度归档）；实现在 ``ledger_split.tail_segments``（#160）。"""
    from . import ledger_split

    return ledger_split.tail_segments(base)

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

    Returns ``{rows, read_bytes, scanned, bad_lines, head_partial, capped,
    errors, vanished, total_bytes}``:

    * ``rows`` — parsed objects, newest first within each segment's own file
      order reversed, segments walked from the live file to the oldest rotation;
    * ``read_bytes`` — bytes ``read()`` actually returned, never a size estimate;
    * ``total_bytes`` — the sum of the segments' sizes, so a reader can compare;
    * ``bad_lines`` — lines that did not parse, counted rather than hidden;
    * ``head_partial`` — fragments dropped because the read began mid-line;
    * ``capped`` — the byte budget, not the data, ended the scan;
    * ``errors`` — ``[{segment, reason}]`` for segments that could not be read;
    * ``vanished`` — segments removed by the writer between listing and reading.

    **A caller must check ``errors``.** An empty ``rows`` beside a non-empty
    ``errors`` means "could not read", not "no records" — that distinction is the
    whole point of returning them separately (QA 7292045188 P0).
    """
    state = {"rows": [], "read_bytes": 0, "scanned": 0, "bad_lines": 0,
             "head_partial": 0, "capped": False, "errors": [], "vanished": 0,
             "total_bytes": 0, "segments_read": 0}
    for segment in segments:
        if not _room(state, len(state["rows"]), limit, max_bytes):
            break
        _scan(segment, state, limit, max_bytes)
    state["rows"] = state["rows"][:limit]
    return state


def failure_text(read: dict, name: str) -> str:
    """The reason **nothing** could be read, or ``""`` when at least one part could.

    One implementation for both audit pages, with the file name as a parameter
    (QA 7292403991 P1): the two copies differed by exactly one constant, which is
    the third time a page-local duplicate of a shared helper was returned
    (``worker.md`` §3.1.0 禁止重复实现).

    The condition is ``segments_read == 0``, not merely "there were errors". A
    stream whose ``.1`` rotation cannot be opened still has a readable live file,
    and calling that 「读取失败」 hides the rows a reader came for (QA 7292403991
    P2-2). Per-segment faults travel via :func:`segment_notes` instead.
    """
    if not read.get("errors") or read.get("segments_read"):
        return ""
    return f"读不出 {name}（存在但读取失败）：{_describe(read['errors'])}"


def segment_notes(read: dict) -> list[str]:
    """One sentence per part that could not be read, for the "not shown" block.

    Separate from :func:`failure_text` on purpose: these are shown **beside** the
    rows that did load, so the reader learns that the history is incomplete
    without losing the part that is complete.
    """
    notes = [f"{_segment_name(item)} 读不出：{item.get('reason')}"
             for item in read.get("errors") or []]
    vanished = int(read.get("vanished") or 0)
    if vanished:
        notes.append(f"{vanished} 段在读取瞬间被写入方轮转掉了，本次没有解析到。")
    return notes


def _describe(errors: list[dict]) -> str:
    """``name：reason`` pairs joined for one line of prose."""
    return "；".join(f"{_segment_name(item)}：{item.get('reason')}"
                     for item in errors)


def _segment_name(item: dict) -> str:
    return Path(str(item.get("segment") or "?")).name


def take(read: dict, out: dict, *, name: str, code: str) -> bool:
    """Copy a read's counters into ``out`` and report whether it failed outright.

    The three pieces every audit view does identically — copy the six counters,
    carry the per-segment notes, ask :func:`failure_text` — were the *fifth*
    copy of one shape (``_fill_rows`` in both views, QA 7292460296's standing
    rule). What differs between the views is only what they do with the rows, so
    that stays in each view and this returns ``True`` when the caller must stop.

    On failure it also sets ``code``/``problem``, empties ``rows`` and zeroes
    ``count``; the caller zeroes whichever other counters it owns.
    """
    for key in ("scanned", "read_bytes", "bad_lines", "capped", "head_partial",
                "total_bytes"):
        out[key] = read[key]
    out["segment_notes"] = segment_notes(read)
    reason = failure_text(read, name)
    if not reason:
        return False
    out["code"] = code
    out["problem"] = reason
    out["rows"] = []
    out["count"] = 0
    return True


def _room(state: dict, have: int, limit: int, max_bytes: int) -> bool:
    """Whether another segment may be read; records the budget as the cause."""
    if have >= limit:
        return False
    if state["read_bytes"] >= int(max_bytes):
        state["capped"] = True
        return False
    return True


def _scan(segment: Path, state: dict, limit: int, max_bytes: int) -> None:
    """Append one segment's newest rows to ``state``, up to both bounds.

    A read failure is recorded in ``state["errors"]`` and the scan continues with
    the next (older) segment: one unreadable rotation must not hide the live file
    beside it, and it must not be reported as "no rows" either.
    """
    budget = int(max_bytes) - state["read_bytes"]
    if budget <= 0:
        state["capped"] = True
        return
    try:
        size = _size(segment)
        start = max(0, size - budget)
        chunk, read = _read_end(segment, start)
        ends_line = _ends_line(segment, start)
    except FileNotFoundError:
        # The writer rotated this segment away while it was being listed. The
        # stream simply has less history this second; the next refresh sees it.
        state["vanished"] += 1
        return
    except OSError as exc:
        state["errors"].append({"segment": str(segment),
                                "reason": f"{type(exc).__name__}: {exc}"})
        return
    state["total_bytes"] += size
    state["read_bytes"] += read
    state["segments_read"] += 1
    lines = chunk.split("\n")
    if start > 0 and not ends_line:
        # Only a fragment is dropped, and only when the previous byte proves the
        # slice began inside a line (QA 7292045188 P1-4).
        lines = lines[1:]
        state["head_partial"] += 1
    _take_rows(lines, state, limit)
    if state["read_bytes"] >= int(max_bytes):
        state["capped"] = True


def _take_rows(lines: list[str], state: dict, limit: int) -> None:
    """Append the newest parsable rows from ``lines``, newest first."""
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


def _parse(text: str) -> dict | None:
    """One line as a JSON object, or ``None`` — an array is not a row here."""
    try:
        row = json.loads(text)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _size(path: Path) -> int:
    """Bytes in ``path``. Raises rather than answering ``0`` for a failed stat.

    ``0`` was the first version's answer, and it is the same number a genuinely
    empty file has — which made an unreadable file render as an empty log
    (QA 7292045188 P0). A caller that cannot size a file has to say so.
    """
    return path.stat().st_size


def _read_end(path: Path, start: int) -> tuple[str, int]:
    """``(text, bytes_read)`` from byte ``start``; ``bytes_read`` is measured.

    ``errors="replace"`` matches :mod:`probes` and :mod:`workbench_ledger_io`:
    the live ledger holds one undecodable byte run (measured), and failing the
    whole tail on it would hide every newer row behind the bad one. The damaged
    line then fails ``json.loads`` and is counted in ``bad_lines``.

    The byte count comes from ``len(raw)`` rather than ``size - start``: a short
    read is possible, and reporting the *intended* span as read was how the P0
    tuple came back with ``read_bytes=60`` while nothing had been read.
    """
    with open(path, "rb") as handle:
        handle.seek(start)
        raw = handle.read()
    return raw.decode("utf-8", "replace"), len(raw)


def _ends_line(path: Path, start: int) -> bool:
    """True when byte ``start`` begins a line, i.e. the byte before it is ``\\n``.

    Returns ``True`` for ``start == 0`` (the whole file is a line sequence) and
    for a file that cannot be probed — the caller only asks this when ``start > 0``.
    """
    if start == 0:
        return True
    with open(path, "rb") as handle:
        handle.seek(start - 1)
        return handle.read(1) == b"\n"


__all__ = ["MAX_BYTES", "MAX_SCAN_ROWS", "failure_text", "locate", "read_tail",
           "segment_notes", "take"]
