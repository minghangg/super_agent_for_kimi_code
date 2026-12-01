"""``ledger.jsonl`` split by month, and the read side that spans the parts.

Why a split rather than a rotation (ISS-160)
--------------------------------------------
The other three streams rotate (``events``/``outbox``/``wss_bus_events``) and
that is right for them: they are diagnostics, and the newest two segments are
the whole of what anyone reads. The ledger is different. It is the **raw
material of statistics** — the weekly report, the "≥30 rows today" rotation
trigger, the receipt check — so rotating it would delete history that is still
being asked questions about.

The chosen shape is therefore lossless:

* ``ledger.jsonl`` is always **the month being written to**;
* when a write belongs to a new month, the whole file is **renamed** to
  ``ledger-YYYY-MM.jsonl``. No row is read, rewritten, re-parsed or dropped;
* readers iterate :func:`family` — every archive plus the live file — so the
  total row count is the same before and after a split.

**Nothing here deletes.** Retention ("drop archives older than N months") is a
separate policy ticket; #160's boundary forbids it.

Bad lines are counted, never silently skipped: the file is carried across the
rename byte-for-byte, and a row that does not parse still occupies its line in
the archive. :func:`read_rows` returns the count of those so a caller can say
how many it could not use.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

LEDGER_NAME = "ledger.jsonl"
ARCHIVE_PREFIX = "ledger-"
ARCHIVE_SUFFIX = ".jsonl"

#: How much of the file to read when asking which month it holds. One row is far
#: shorter than this; the seek only ever splits a row longer than 4 KiB, and the
#: line scan in :func:`_tail_row` answers ``""`` rather than a fragment.
TAIL_BYTES = 4096


class LedgerSplitError(RuntimeError):
    """A split was asked for and the filesystem refused it."""


# ------------------------------------------------------------------- naming
def month_of(value) -> str:
    """``"YYYY-MM"`` for an ISO timestamp, ``""`` when it cannot be read.

    Local time is deliberate: the ledger's own ``t`` is written with
    ``datetime.now()`` (no offset) by two of its three writers, so reading it
    back as UTC would move a row across the month boundary near midnight.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return ""
    return stamp.strftime("%Y-%m")


def archive_name(month: str, taken: set[str]) -> str:
    """``ledger-YYYY-MM.jsonl``, with a numeric suffix if that name is already used.

    The suffix exists for one real case: a backfill writes rows for a month
    whose archive is already on disk. Overwriting it would lose rows, and
    appending to it would put two segments under one name, so the second one
    gets its own.
    """
    base = f"{ARCHIVE_PREFIX}{month}{ARCHIVE_SUFFIX}"
    if base not in taken:
        return base
    index = 2
    while f"{ARCHIVE_PREFIX}{month}-{index}{ARCHIVE_SUFFIX}" in taken:
        index += 1
    return f"{ARCHIVE_PREFIX}{month}-{index}{ARCHIVE_SUFFIX}"


def active_path(root) -> Path:
    return Path(root) / LEDGER_NAME


def archives(root) -> list[Path]:
    """Archive segments, oldest month first. Sorted by name so it is stable.

    Every name that matches the pattern is listed, **including one that is not
    a regular file**: silently dropping it would make a name that cannot be read
    look like a month that was never written, and the two answers differ for
    whoever is counting rows. :func:`read_rows` reports the failure instead.
    """
    root = Path(root)
    if not root.is_dir():
        return []
    found = [p for p in root.glob(f"{ARCHIVE_PREFIX}*{ARCHIVE_SUFFIX}")
             if p.name != LEDGER_NAME]
    return sorted(found, key=lambda p: p.name)


def family(root) -> list[Path]:
    """Every segment, **oldest first**, with the live file last.

    The order is the reading order: a caller that walks this list sees rows in
    the order they were written, ignoring the case where a backfilled archive
    sorts before the month it really covers (its rows carry their own ``t``).
    """
    parts = archives(root)
    live = active_path(root)
    if live.is_file():
        parts.append(live)
    return parts


# ------------------------------------------------------------------- reading
def _parse(line: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _tail_row(path: Path) -> dict | None:
    size = path.stat().st_size
    start = max(0, size - TAIL_BYTES)
    with open(path, "rb") as fh:
        fh.seek(start)
        chunk = fh.read().decode("utf-8", "replace")
    lines = chunk.splitlines()
    if start > 0:
        lines = lines[1:]
    for line in reversed(lines):
        row = _parse(line)
        if row is not None:
            return row
    return None


def _scan(path) -> tuple[list[dict], int]:
    """``(rows, bad)`` for one segment; ``OSError`` propagates to the caller."""
    rows: list[dict] = []
    bad = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = _parse(line)
            if row is None:
                bad += 1
            else:
                rows.append(row)
    return rows, bad


def iter_rows(parts, *, errors: list[str] | None = None):
    """Yield the parsable rows of ``parts`` in order; bad lines are skipped.

    Two callers scan the ledger family with the same four lines of open/parse
    per segment (the rotation record and the liveness seed), so the scan lives
    here once. An unreadable **segment** is appended to ``errors`` and the scan
    continues with the next one: one broken part must not hide the rows in the
    others, and it must not be reported as "nothing there" either.
    """
    for path in parts:
        try:
            rows, _bad = _scan(path)
        except OSError as exc:
            if errors is not None:
                errors.append(f"{Path(path).name} 读不出：{type(exc).__name__}: {exc}")
            continue
        yield from rows


def read_rows(root, *, segments: list[Path] | None = None,
              errors: list[str] | None = None) -> tuple[list[dict], int]:
    """``(rows, bad)`` over every segment; ``bad`` counts lines that did not parse.

    An unreadable **segment** is appended to ``errors`` instead of being skipped
    silently: "the file is empty" and "I could not open it" are different
    answers, and a statistics reader that confuses them under-reports.
    """
    rows: list[dict] = []
    bad = 0
    for path in (segments if segments is not None else family(root)):
        try:
            found, broken = _scan(path)
        except OSError as exc:
            if errors is not None:
                errors.append(f"{Path(path).name} 读不出：{type(exc).__name__}: {exc}")
            continue
        rows.extend(found)
        bad += broken
    return rows, bad


# ------------------------------------------------------------------- writing
def _archive(root: Path) -> str:
    """Rename the live file to its own month's archive; return the new name.

    The month comes from the file's **last row**, not from the row being
    appended: the bytes on disk belong to whichever month wrote them. A file
    whose last row has no readable ``t`` falls back to its mtime, and one that
    is empty is not rotated at all (the caller checks that first).
    """
    live = active_path(root)
    old_month = month_of((_tail_row(live) or {}).get("t"))
    if not old_month:
        old_month = dt.datetime.fromtimestamp(live.stat().st_mtime).strftime("%Y-%m")
    taken = {p.name for p in archives(root)}
    target = root / archive_name(old_month, taken)
    try:
        os.replace(live, target)
    except FileNotFoundError:
        # Another writer rotated it between our read and our rename. Its target
        # holds the same bytes, so this is the expected race, not a fault.
        return target.name
    return target.name


def stamped(rec: dict) -> dict:
    """``rec`` plus the ``t`` a ledger row carries when the caller left it out.

    The engine-side writer stamps ``t`` itself; the ctx gate's rows did not, so
    both went through this one rule rather than each deciding separately what a
    row without a timestamp means.
    """
    out = dict(rec)
    if not out.get("t"):
        out["t"] = dt.datetime.now().isoformat(timespec="seconds")
    return out


def append(root, row: dict, *, split: str = "monthly") -> dict:
    """Append one row, splitting first when it belongs to a new month.

    Returns ``{path, archived_to, bad}``. ``bad`` is the number of unparsable
    lines carried across by this split (``0`` when no split happened); the
    caller reports it, because a split is exactly the moment a person would
    want to know that a line they wrote is unreadable.

    **Failures propagate.** A ledger write that cannot land is a fact the
    writer must see: the callers keep their own "do not break the decision"
    handling, but this function does not pretend the write succeeded.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    live = active_path(root)
    archived = ""
    bad = 0
    if split == "monthly" and live.is_file() and live.stat().st_size:
        row_month = month_of(row.get("t")) or dt.datetime.now().strftime("%Y-%m")
        last_month = month_of((_tail_row(live) or {}).get("t"))
        if last_month and last_month != row_month:
            _, bad = read_rows(root, segments=[live])
            archived = _archive(root)
    with open(live, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"path": str(live), "archived_to": archived, "bad": bad}
