"""One read of the ledger family: rows, per-line faults, blank lines (#160).

Why this is its own module
--------------------------
The ledger is split by month (``ledger_split``), so "what does the ledger hold"
is a question about several files. Four readers ask it — export, the import
duplicate check, search, and the audit page — and the config view asks a
variant. One implementation here is what makes the split invisible to them; a
copy per reader is how one of them reports a shortened history as complete.

It lives outside ``ledger_split`` because that module's subject is the split —
naming, archiving, appending — and this one is about reading. Keeping them
together pushed the split module past the 300 logic-line target.
"""
from __future__ import annotations

from pathlib import Path

from . import ledger_split, log_rotate


def read_family(live) -> tuple[list[dict], list[dict], int]:
    """``(rows, problems, blank)`` for the family ``live`` belongs to."""
    return _scan(ledger_split.reading_order(live))


def _scan(segments) -> tuple[list[dict], list[dict], int]:
    """The shared scan; ``segments`` is already in reading order."""
    rows: list[dict] = []
    problems: list[dict] = []
    blank = 0
    for segment in segments:
        try:
            raw = Path(segment).read_bytes()
        except OSError as exc:
            raise OSError(
                f"读不出 {segment}：{type(exc).__name__}: {exc}") from None
        found, bad, empty = decode(raw, Path(segment).name)
        rows.extend(found)
        problems.extend(bad)
        blank += empty
    return rows, problems, blank


def decode(raw: bytes, name: str) -> tuple[list[dict], list[dict], int]:
    """One segment's rows. Line numbers are this segment's own."""
    rows: list[dict] = []
    problems: list[dict] = []
    blank = 0
    for number, chunk in enumerate(raw.split(b"\n"), start=1):
        if not chunk.strip():
            blank += 1
            continue
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            problems.append({"line": number, "segment": name,
                             "reason": f"decode: {exc.reason}",
                             "offset": exc.start})
            continue
        row = ledger_split.parse_row(text)
        if row is None:
            problems.append({"line": number, "segment": name,
                             "reason": "json: 或顶层不是对象"})
        elif not log_rotate.is_marker(row):
            rows.append(row)
    return rows, problems, blank
