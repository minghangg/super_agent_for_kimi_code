"""Two-segment JSONL rotation, and the record of the range it discarded.

Why this module exists (ISS-160)
--------------------------------
``store.log_event``/``store.log_outbox`` and ``session_ledger._rotate_if_needed``
already move the current file to ``.1``, ``.1`` to ``.2`` and delete ``.2``. That
half is right:
at most three files exist, so disk use is bounded. What neither did was **say
what the move discarded**, which is what ``wss_bus._rotate_events`` records and
what #160 asked for: ``events.jsonl`` losing 10 000 rows used to be
indistinguishable, after the fact, from those rows never existing.

So the move itself stays the same and gets one addition: the fresh segment
starts with a marker row naming the range that left. The marker is written
**before** the caller appends its next record, so it is always line 1.

Two bounds are recorded, one per basis:

``basis="seq"``
    The rows carry a monotonic ``seq`` (the session stream). ``lo``/``hi`` are
    the first and last ``seq`` of the segment that just left.
``basis="index"``
    The rows carry no ``seq`` (the engine's own stream, ``store.log_event``).
    ``lo``/``hi`` are that segment's first and last **row numbers**, 1-based.
    Inventing a ``seq`` here would claim an identity the rows never had, and a
    reader comparing it against the next segment's numbering would be misled.

The marker's own type is :data:`MARKER_TYPE`; it is not a lifecycle event, and
the readers that replay the session stream (``session_events.replay``) skip
unknown types, so a marker costs no state.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

#: The row type a rotated segment starts with. Also what ``log_event`` writers
#: never produce, so a reader can tell the marker from data.
MARKER_TYPE = "event.log.rotated"

#: How much of the tail to read when probing the last row. One row is far
#: shorter than this; a bound that would split a row is handled by the line
#: scan in :func:`_tail_row`.
TAIL_BYTES = 4096

DEFAULT_EVENT_MAX_LINES = 10_000
DEFAULT_OUTBOX_MAX_LINES = 5_000
DEFAULT_WSS_EVENTS_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_LEDGER_SPLIT = "monthly"
LEDGER_SPLITS = ("monthly", "none")

#: Lock file taken around "count, maybe rotate, append" for a segment whose
#: writer does not pass ``locked=True``. The same name the session stream uses,
#: because it guards the same file.
_LOCK_NAME = "events.lock"


class LogRotateError(RuntimeError):
    """A rotation was asked for and the filesystem refused it."""


# --------------------------------------------------------------------- limits
def _positive_int(value) -> int | None:
    """``value`` when it is a usable positive integer, else ``None``.

    ``bool`` is excluded on purpose: ``True`` is an ``int`` in Python, and a
    configuration flipped with ``true`` must not silently become a limit of 1.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def limits(cfg: dict | None) -> dict:
    """The four rotation knobs, resolved with one precedence rule.

    ``logs.<key>`` wins, then the historical ``store`` spelling, then the
    built-in default. The two sections do not share key names — ``logs`` says
    ``events_max_lines`` while ``store`` says ``max_event_lines`` — and that is
    ``STORE_NAMES`` below: reading ``store["events_max_lines"]`` would miss
    every deployment that already sets the old key, which is the whole point of
    keeping it as the second source.

    ``store`` is kept rather than migrated away: it is a published key in
    ``config_defaults``, and a deployment that sets it today must keep rotating
    at the value it set. Reading only ``logs`` would silently change behaviour
    on upgrade.
    """
    cfg = cfg or {}
    logs = cfg.get("logs") or {}
    store = cfg.get("store") or {}
    if not isinstance(logs, dict):
        logs = {}
    if not isinstance(store, dict):
        store = {}

    def pick(key: str, fallback: int, store_key: str) -> int:
        for source, name in ((logs, key), (store, store_key)):
            found = _positive_int(source.get(name))
            if found is not None:
                return found
        return fallback

    return {
        "events_max_lines": pick("events_max_lines", DEFAULT_EVENT_MAX_LINES,
                                 "max_event_lines"),
        "outbox_max_lines": pick("outbox_max_lines", DEFAULT_OUTBOX_MAX_LINES,
                                 "max_outbox_lines"),
        "wss_events_max_bytes": pick("wss_events_max_bytes",
                                     DEFAULT_WSS_EVENTS_MAX_BYTES, ""),
        "ledger_split": ledger_split(cfg),
    }


def ledger_split(cfg: dict | None) -> str:
    """``"monthly"`` or ``"none"``; anything else is a configuration error.

    Raised rather than defaulted: ``ledger_split: "month"`` (a typo) that fell
    back to ``monthly`` would look configured and behave differently, and the
    whole point of the key is that the operator can turn the split off.
    """
    logs = (cfg or {}).get("logs") or {}
    raw = logs.get("ledger_split") if isinstance(logs, dict) else None
    if raw is None or raw == "":
        return DEFAULT_LEDGER_SPLIT
    text = str(raw).strip().lower()
    if text not in LEDGER_SPLITS:
        raise LogRotateError(
            f"logs.ledger_split 只接受 {LEDGER_SPLITS}，收到 {raw!r}")
    return text


# ---------------------------------------------------------------------- probes
def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def _parse_row(line: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def is_marker(row: dict | None) -> bool:
    """Whether ``row`` is the rotation marker this module writes."""
    return isinstance(row, dict) and row.get("type") == MARKER_TYPE


def _head_row(path: Path) -> dict | None:
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            row = _parse_row(line)
            if row is not None and not is_marker(row):
                return row
    return None


def _tail_row(path: Path) -> dict | None:
    """The last parsable row, read from the end.

    A row longer than :data:`TAIL_BYTES` would be cut in half by the seek; the
    window then holds no complete row, and the honest answer is ``None`` rather
    than the fragment's parse failure.
    """
    size = path.stat().st_size
    start = max(0, size - TAIL_BYTES)
    with open(path, "rb") as fh:
        fh.seek(start)
        chunk = fh.read().decode("utf-8", "replace")
    lines = chunk.splitlines()
    if start > 0:
        lines = lines[1:]
    for line in reversed(lines):
        row = _parse_row(line)
        if row is not None:
            return row
    return None


def _seq(row: dict | None) -> int:
    if not row:
        return 0
    value = row.get("seq")
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def data_rows(path) -> int:
    """Rows of data in ``path``, marker rows excluded.

    The bound is on data rows: a marker occupies line 1 of a freshly rotated
    segment, and counting it would rotate one row early on every restart (the
    count is re-established from the file, see ``Store.__init__``).
    """
    path = Path(path)
    if not path.is_file():
        return 0
    count = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.strip() and not is_marker(_parse_row(line)):
                count += 1
    return count


def bounds(path: Path) -> tuple[int, int, str]:
    """``(lo, hi, basis)`` for the rows in ``path``; ``(0, 0, "")`` when empty.

    ``seq`` is preferred whenever both ends carry one. A file whose head has a
    ``seq`` but whose tail does not (a truncated write) is read as ``index``:
    a half-recorded range is worse than a coarser one that is true.

    The marker this module writes is skipped when probing the head, so a
    segment rotated twice reports its **own** rows, not the previous range.
    """
    path = Path(path)
    if not path.is_file():
        return 0, 0, ""
    head = _head_row(path)
    tail = _tail_row(path)
    lo, hi = _seq(head), _seq(tail)
    if lo and hi:
        return lo, hi, "seq"
    count = data_rows(path)
    if not count:
        return 0, 0, ""
    return 1, count, "index"


def event_line_limit(cfg: dict | None = None, *, override: int | None = None) -> int:
    """The row bound for ``events.jsonl`` — **one owner** (#160 QA P0-1).

    Two writers append to that file (``session_ledger.emit`` and
    ``sess_events.emit``), so the bound has to be one answer. Two
    implementations meant a deployment that configured 100 still got 10 000
    whenever a create/restore went through ``dispatch_cli``.

    Precedence, first match wins:

    1. ``override`` when a caller passed one that differs from the built-in
       default (``sess_events.MAX_EVENT_LINES`` is a published seam a test
       narrows to 2, and ``session_ledger`` has the same attribute);
    2. ``logs.events_max_lines``, then ``store.max_event_lines``, then the
       built-in default (:func:`limits`).

    A constant equal to the default counts as "untouched", not as "configured
    to 10 000": otherwise the shipped default would permanently outrank the
    configuration, which is exactly the bug this repairs.
    """
    if override is not None and int(override) != DEFAULT_EVENT_MAX_LINES:
        return int(override)
    return limits(cfg)["events_max_lines"]


def append_bounded(path, record: dict, limit: int, *, locked: bool = False) -> None:
    """Append one row, rotating first when the file is at its bound.

    The count is **derived, not remembered** (#160 QA P0-1, P7-1): it comes from
    :mod:`super_agent.log_rows`, which keeps a small counter beside the segment
    and falls back to a real recount whenever that counter is missing or stale.
    Two processes no longer have to agree on a memory counter, and ``N`` appends
    cost ``O(N)`` reads rather than ``O(N^2)``.

    ``locked=True`` means the caller already holds the stream's file lock and
    must own the rotate-and-append sequence itself; this function then only
    appends. Callers that hold no lock (``Store.log_event``) get the whole
    sequence under the stream lock taken here.
    """
    path = Path(path)
    if locked:
        _append_line(path, record)
        return
    from . import log_rows, session_ledger

    with session_ledger._FileLock(path.with_name(_LOCK_NAME)):
        rows = log_rows.read_count(path)
        if rows >= limit:
            rotate(path)
            rows = 0
            log_rows.forget(path)
        _append_line(path, record)
        log_rows.save_count(path, rows + 1)


def _append_line(path: Path, record: dict) -> None:
    """One line, UTF-8, LF-terminated. The only place a row is written."""
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


# -------------------------------------------------------------------- rotation
def rotate(path, *, marker: bool = True) -> dict:
    """Move ``path`` to ``.1``, ``.1`` to ``.2``, drop ``.2``, seed the marker.

    Returns ``{lo, hi, basis, recorded, moved_to}``. ``recorded`` is ``False``
    when there was nothing to rotate (absent or empty file) — a marker naming
    an empty range would read as "10 000 rows were dropped" to a human.

    **Failures propagate.** A rotation that cannot move the file must stop the
    caller: continuing to append means the segment silently grows past its
    bound, which is the defect #160 is about. ``OSError`` is left as-is rather
    than wrapped so the caller's own message can name its own file.
    """
    path = Path(path)
    second = path.with_name(path.name + ".2")
    first = path.with_name(path.name + ".1")
    lo, hi, basis = bounds(path)
    from . import log_rows

    # The counter belongs to the segment it describes, so it moves with the file:
    # forget *before* the rename would delete the count of the segment that just
    # arrived, and forget after every rename would leave a stale one. Order:
    # drop ``.2``'s, move ``.1``→``.2`` (its count is now about a dropped file,
    # so forget it), move ``path``→``.1`` (forget the outgoing count), and leave
    # the fresh segment with none — its rows are zero and the marker is not data.
    if second.exists():
        second.unlink()
    log_rows.forget(second)
    if first.exists():
        os.replace(first, second)
        log_rows.forget(second)
    if path.exists():
        os.replace(path, first)
        log_rows.forget(first)
    log_rows.forget(path)
    recorded = False
    if marker and basis:
        row = {"type": MARKER_TYPE, "at": _now(), "lo": lo, "hi": hi,
               "basis": basis, "segment": path.name}
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        recorded = True
    return {"lo": lo, "hi": hi, "basis": basis, "recorded": recorded,
            "moved_to": first.name}
