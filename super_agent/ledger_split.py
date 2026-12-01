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
from pathlib import Path

from . import ledger_lock, ledger_swap

LEDGER_NAME = "ledger.jsonl"
ARCHIVE_PREFIX = "ledger-"
ARCHIVE_SUFFIX = ".jsonl"

#: How much of the file to read when asking which month it holds. One row is far
#: shorter than this; the seek only ever splits a row longer than 4 KiB, and the
#: line scan in :func:`_tail_row` answers ``""`` rather than a fragment.
TAIL_BYTES = 4096


#: How many times a split re-reads the live file before giving up. A peer that
#: keeps appending past this is stuck, and stopping beats truncating a row away.
TRUNCATE_RETRIES = 5


class LedgerSplitError(RuntimeError):
    """The ledger could not be split or appended, and staying quiet would lose a row."""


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
        row = parse_row(line)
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


# ------------------------------------------------------------------- writing
def _archive(root: Path) -> tuple[str, int]:
    """Move the live file's rows into its own month's archive; return ``(name, bad)``.

    The month comes from the file's **last row**, not from the row being
    appended: the bytes on disk belong to whichever month wrote them. A last row
    with no readable ``t`` falls back to the file's mtime — the same rule
    :func:`_last_month` uses to decide *whether* to split, so the two cannot
    disagree (#160 QA P2). An empty file is not rotated at all (the caller
    checks that first).

    **Why copy-then-truncate rather than rename** (#160 QA P0-2). On Windows a
    file with *any* open handle cannot be renamed — ``WinError 32`` — and the
    handles here are not a rare accident: the audit page may be reading, an
    editor may have it open, and another writer may be mid-append. Renaming
    therefore fails exactly when the ledger is busy, and the caller loses the
    row. Copying the bytes to the archive name and then truncating the live file
    works regardless of who else holds it open (append-mode handles tolerate
    both), and the row count across the family is still preserved because the
    copy is byte-for-byte.

    The copy is verified before the live file is truncated: a short write must
    not delete history. If the archive cannot be written at all, the live file
    is left untouched and the error propagates.

    **A failed swap leaves the archive as it found it** (#160 QA 新-a): the rows
    that arrived mid-window are appended while the live file is still whole, so
    keeping them would put the same rows on disk twice. :func:`ledger_swap.swap`
    rewinds the archive and, when it created the file, removes it.

    ``bad`` is counted over the archive's **final** bytes (#160 QA 新-b): the
    unreadable lines that arrive inside the copy window are carried into the
    archive, and a count taken from the first read under-reported them.
    """
    live = active_path(root)
    old_month = _last_month(live)
    if not old_month:
        # No row carries a readable ``t``: the file is a hand-made or truncated
        # one. mtime is then the only evidence of when it was written, and using
        # it keeps the split working instead of failing the append.
        old_month = dt.datetime.fromtimestamp(live.stat().st_mtime).strftime("%Y-%m")
    taken = {p.name for p in archives(root)}
    target = root / archive_name(old_month, taken)
    from . import ledger_read

    try:
        ledger_swap.swap(live, target)
    except ledger_swap.SwapRefused as exc:
        raise LedgerSplitError(str(exc)) from exc
    try:
        archived = target.read_bytes()
    except OSError as exc:
        # The split already happened: say so, or the caller reads this as "the
        # append failed" and writes the row a second time.
        raise LedgerSplitError(
            f"切分已完成（{live.name} 已清空），但重算归档 {target.name} 的坏行数时"
            f"读不出（{type(exc).__name__}: {exc}）；行未丢，跳过计数未知") from None
    _rows, problems, _blank = ledger_read.decode(archived, target.name)
    return target.name, len(problems)


def _last_month(live: Path) -> str:
    """The month the live file's rows belong to.

    The last row's ``t`` is the answer; when that row has no ``t``, the last row
    **that does** is. Falling back to the file's mtime was wrong (#160 QA P2
    round 2): a file written in January but touched today by a backup or a copy
    would be archived as this month, putting months of rows in the wrong archive.
    A timestamp on a row is a fact about that row; mtime is a fact about the
    filesystem.

    Only a file with **no** readable ``t`` at all falls back to mtime, and that
    case is stated at the call site rather than guessed here.
    """
    found = month_of((_tail_row(live) or {}).get("t"))
    if found:
        return found
    try:
        with open(live, "r", encoding="utf-8", errors="replace") as fh:
            for line in reversed(fh.readlines()):
                stamp = month_of((parse_row(line) or {}).get("t"))
                if stamp:
                    return stamp
    except (OSError, ValueError):
        return ""
    return ""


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

    The whole "read the month, rename, append" sequence runs under a
    cross-process lock (#160 QA P0-2): without it two writers that both see the
    boundary rename twice, and on Windows the second one meets an open handle.

    **Failures propagate.** A ledger write that cannot land is a fact the writer
    must see — :class:`LedgerSplitError` for a stuck split, ``OSError`` for a
    refused append. The callers keep their own "do not break the decision"
    handling, but this function never pretends a lost row was written.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    live = active_path(root)
    archived = ""
    bad = 0
    with ledger_lock.LedgerLock(root / ledger_lock.LOCK_NAME):
        if split == "monthly" and live.is_file() and live.stat().st_size:
            row_month = month_of(row.get("t")) or dt.datetime.now().strftime("%Y-%m")
            last_month = _last_month(live)
            if last_month and last_month != row_month:
                archived, bad = _archive(root)
        with open(live, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"path": str(live), "archived_to": archived, "bad": bad}
