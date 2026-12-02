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
* when a write belongs to a new month, the whole file is copied to
  ``ledger-YYYY-MM.jsonl`` and then emptied. No row is read, rewritten,
  re-parsed or dropped (copied, not renamed, because Windows refuses to rename a
  file anyone holds open — #160 QA P0-2);
* readers iterate :func:`family` — every archive plus the live file — so the
  total row count is the same before and after a split.

**Nothing here deletes.** Retention ("drop archives older than N months") is a
separate policy ticket; #160's boundary forbids it.

Bad lines are counted, never silently skipped: the file is carried across
byte-for-byte, and a row that does not parse still occupies its line in the
archive. :func:`read_rows` returns the count of those so a caller can say how
many it could not use.

This module is the **read** side — naming rules, the family, parsing. The write
side (deciding when to split, taking the lock, emptying the file) is
:mod:`super_agent.ledger_split_write`; the three names below forward to it so
callers keep one import.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

LEDGER_NAME = "ledger.jsonl"
ARCHIVE_PREFIX = "ledger-"
ARCHIVE_SUFFIX = ".jsonl"


class LedgerSplitError(RuntimeError):
    """The ledger could not be split or appended, and staying quiet would lose a row."""


#: The write half lives in :mod:`super_agent.ledger_split_write` (#172): that is
#: the part that was growing, and this module is the read side. The three names
#: below stay importable from here so no caller had to change, and each forwards
#: **inside** the call: the write module imports these naming rules, so a
#: top-level import back would be a cycle whose outcome depended on import order.
def append(root, row: dict, *, split: str = "monthly") -> dict:
    """Append one row, splitting first when it belongs to a new month.

    Forwarder. The lock, the split and the failure contract are explained in
    :func:`super_agent.ledger_split_write.append`.
    """
    from . import ledger_split_write
    return ledger_split_write.append(root, row, split=split)


def stamped(rec: dict) -> dict:
    """``rec`` plus the ``t`` a ledger row carries when the caller left it out."""
    from . import ledger_split_write
    return ledger_split_write.stamped(rec)


def _last_month(live) -> str:
    """The month the live file's rows belong to; see ``ledger_split_write``."""
    from . import ledger_split_write
    return ledger_split_write._last_month(Path(live))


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


def reading_order(live) -> list[Path]:
    """The segments a reader must open for ``live``, oldest first.

    ``live`` is the file the caller resolved (its own name may differ from
    ``ledger.jsonl`` in a fixture root), and the answer is the monthly family
    when ``live`` belongs to one. Anything else is read alone: a caller pointing
    at a snapshot or another stream keeps the single-file behaviour.

    One function so the four readers cannot disagree about whether the archives
    exist (#160 QA P0-3).
    """
    live = Path(live)
    parts = family(live.parent)
    if live.name in {p.name for p in parts}:
        return parts
    return [live]


def tail_segments(base) -> list[Path]:
    """Every segment a tail reader must walk, **newest first**.

    ``base`` is the live file a page resolved. For the ledger this is the live
    file followed by the monthly archives in reverse; for every other stream it
    is the numeric rotations (``.1``, ``.2``), which ``session_events.segments``
    already owns. One function so the audit page cannot be the only reader that
    forgot the months (#160 QA P0-3).
    """
    from .session_events import segments as rotations

    base = Path(base)
    found = rotations(base)
    if base.name != LEDGER_NAME:
        return found
    return found + list(reversed(archives(base.parent)))


# ------------------------------------------------------------------- reading
def parse_row(line: str) -> dict | None:
    """One parsable ledger row, or ``None`` (blank, bad JSON, not an object)."""
    line = line.strip()
    if not line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _scan(path) -> tuple[list[dict], int]:
    """``(rows, bad)`` for one segment; ``OSError`` propagates to the caller."""
    rows: list[dict] = []
    bad = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = parse_row(line)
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
