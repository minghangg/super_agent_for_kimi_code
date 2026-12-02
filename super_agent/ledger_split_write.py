"""The writing half of the ledger split: which archive a row goes to, and when.

Split out of :mod:`super_agent.ledger_split` in #172. That module is the *read*
side (naming, families, parsing) and was already at the 300-logic-line target;
the two #172 fixes belonged to the write path, so they were the moment to move
"where does this row go, and is it safe to empty the file" into its own module.
``ledger_split`` re-exports the three entry points, so callers keep one name.

Nothing here deletes. A failed archive is rolled back by
:mod:`super_agent.ledger_swap` and reported as :class:`LedgerSplitError`.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import ledger_lock, ledger_swap
from .ledger_split import (
    LedgerSplitError,
    active_path,
    archive_name,
    month_of,
    parse_row,
)

#: How much of the file to read when asking which month it holds. One row is far
#: shorter than this; the seek only ever splits a row longer than 4 KiB, and the
#: line scan in :func:`_tail_row` answers ``""`` rather than a fragment.
TAIL_BYTES = 4096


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


def _archive(root: Path) -> tuple[str, int, bool]:
    """Move the live file's rows into its own month's archive.

    Returns ``(name, bad, newline_added)``: the archive's name, the number of
    lines in it that do not parse, and whether its last line had to be
    terminated before the window's rows could be appended (#172).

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

    ``newline_added`` says the live file's last line had no ``\\n`` and
    :func:`ledger_swap.swap` terminated it in the archive (#172). It is a fact
    worth reporting: the file was written by something other than this module.
    """
    from . import ledger_read
    from .ledger_split import archives

    live = active_path(root)
    old_month = _last_month(live)
    if not old_month:
        # No row carries a readable ``t``: the file is a hand-made or truncated
        # one. mtime is then the only evidence of when it was written, and using
        # it keeps the split working instead of failing the append.
        old_month = dt.datetime.fromtimestamp(live.stat().st_mtime).strftime("%Y-%m")
    taken = {p.name for p in archives(root)}
    target = root / archive_name(old_month, taken)

    try:
        swap = ledger_swap.swap(live, target)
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
    return target.name, len(problems), swap["newline_added"]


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

    Returns ``{path, archived_to, bad, newline_added}``. ``bad`` is the number
    of unparsable lines carried across by this split (``0`` when no split
    happened); the caller reports it, because a split is exactly the moment a
    person would want to know that a line they wrote is unreadable.
    ``newline_added`` is true when the split had to terminate an unterminated
    last line before the archive could be appended to (#172); also ``False``
    when no split happened.

    The whole "read the month, rename, append" sequence runs under a
    cross-process lock (#160 QA P0-2): without it two writers that both see the
    boundary rename twice, and on Windows the second one meets an open handle.
    Taking that lock is inside the failure handling (#172): its own error is the
    same named refusal as a stuck split, because both mean "this row did not
    land" and the caller only handles :class:`LedgerSplitError`.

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
    newline_added = False
    try:
        with ledger_lock.LedgerLock(root / ledger_lock.LOCK_NAME):
            if split == "monthly" and live.is_file() and live.stat().st_size:
                row_month = month_of(row.get("t")) or dt.datetime.now().strftime("%Y-%m")
                last_month = _last_month(live)
                if last_month and last_month != row_month:
                    archived, bad, newline_added = _archive(root)
            with open(live, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except ledger_lock.LedgerLockError as exc:
        # Taking the lock is part of "write this row" (#172): a lock that cannot
        # be opened or is held past the timeout is a refused write, not an
        # exception that escapes the caller's ``SessionLedgerError`` handling.
        raise LedgerSplitError(f"{exc}；本次行未写入") from None
    return {"path": str(live), "archived_to": archived, "bad": bad,
            "newline_added": newline_added}
