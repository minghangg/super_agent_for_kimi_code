"""The loop's own JSONL trail, and the stack it leaves behind when it stalls.

Why (#208, P4-5): ``events.jsonl`` answers "what did the engine decide"; it does
not answer "was the loop turning". A stall -- a thread that never returns from a
round -- used to leave the next reader with a heartbeat that stopped moving and
no evidence of *where*. So this module owns one small file,
``engine_loop.jsonl``, with one row per round
(``{"at", "round_seq", "phase", "result"}``) and one stack snapshot when a round
does not come back. It is deliberately **not** the engine's event stream: the
bound here is by **bytes** (a stack row is large, a round row is not), and a
person with no engine knowledge must be able to read it.

The three properties callers rely on:

* **bounded disk.** Rotates by size, keeps at most ``keep`` segments (live
  included). A single row larger than the bound is written whole, never split:
  a truncated JSON line is worse than an oversized one.
* **a stall is dated and located.** :func:`stall` captures every thread of this
  process through :mod:`super_agent.engine_stall` (file, line, function -- no
  locals, no configuration bodies, no credential values), with each thread named
  so the engine thread is tellable from a component thread. A local stall also
  writes a unique ``engine_stall_<time>_*.txt`` beside the JSONL row.
* **a clean stop is not a crash.** :func:`stop` writes ``result="stopped"``;
  only an explicit stall row reads ``"stalled"``. Nothing here infers "crashed"
  from a missing row -- that judgement belongs to the health reader.

Wiring into :class:`super_agent.runner.Runner` is a separate card; this module
imports no runner and no engine.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
from pathlib import Path

from . import engine_stall

#: File name under the state root. A constant so the reader and the writer
#: cannot drift into two spellings.
FILE_NAME = "engine_loop.jsonl"

ROUND_TYPE = "engine_loop.round"
STALL_TYPE = "engine_loop.stall"
STOP_TYPE = "engine_loop.stop"

#: Defaults chosen for a round row of a few hundred bytes and a stack row of a
#: few kilobytes: 4 MiB per segment, three segments (live + two archives), so
#: the whole trail is bounded at 12 MiB without any configuration.
DEFAULT_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_KEEP_SEGMENTS = 3

#: Keys whose value is never written, in a round result or anywhere else. The
#: match is on the **name**, so a token pasted into a result dict is dropped
#: even when the caller did not think of it.
_SECRET_KEYS = frozenset({
    "token", "api_key", "apikey", "secret", "secret_key", "access_key",
    "password", "passwd", "credential", "credentials", "authorization",
    "private_key", "auth",
})
_SECRET_SUFFIXES = ("_token", "_secret", "_password", "_credential",
                    "_api_key", "_private_key")

_REDACTED = "<redacted>"

#: How deep a nested result is walked. A result is a summary; a structure
#: deeper than this is not one, and walking it has no reader.
_MAX_DEPTH = 3
#: How many items of a list are kept. Same reason: a bound, not a dump.
_MAX_LIST = 50

class EngineLoopLogError(RuntimeError):
    """A caller asked for a trail the filesystem or the arguments refuse."""


def path_for(root) -> Path:
    """``<root>/engine_loop.jsonl`` -- the one place the name is joined."""
    return Path(root) / FILE_NAME


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _positive_int(value, name: str) -> int:
    """A usable positive integer, or ``ValueError``.

    ``bool`` is excluded: ``True`` is an ``int`` in Python, and a configuration
    flipped with ``true`` must not become a one-byte bound.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EngineLoopLogError(f"{name} 必须是正整数，收到 {value!r}")
    return value


def _round_seq(value) -> int:
    """``round_seq`` as a non-negative int; ``None`` means "no round yet" (0)."""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise EngineLoopLogError(f"round_seq 必须是整数，收到 {value!r}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise EngineLoopLogError(f"round_seq 必须是整数，收到 {value!r}") from exc
    if number < 0:
        raise EngineLoopLogError(f"round_seq 不能为负，收到 {value!r}")
    return number


def _is_secret_key(key: str) -> bool:
    low = str(key).strip().lower().replace("-", "_")
    return low in _SECRET_KEYS or low.endswith(_SECRET_SUFFIXES)


def _safe_value(value, depth: int = 0):
    """A result reduced to JSON scalars, secret-named keys redacted.

    Unknown objects become ``<TypeName>``, never ``str(value)``: a config
    object's ``__str__`` is exactly the text that can carry a credential.
    """
    if depth > _MAX_DEPTH:
        return "<nested>"
    if isinstance(value, str):
        return engine_stall.scrub(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(key): (_REDACTED if _is_secret_key(key)
                           else _safe_value(item, depth + 1))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, depth + 1) for item in list(value)[:_MAX_LIST]]
    return f"<{type(value).__name__}>"


def _rotate(path: Path, keep: int) -> None:
    """Shift ``live -> .1 -> ... -> .(keep-1)`` and drop the oldest.

    ``keep`` counts the live file (``keep=1`` removes it), so ``keep=3`` leaves
    ``.1`` and ``.2`` and never ``.3``.
    """
    def segment(number: int) -> Path:
        return path.with_name(f"{path.name}.{number}")

    if keep <= 1:
        path.unlink(missing_ok=True)
        return
    segment(keep - 1).unlink(missing_ok=True)
    for number in range(keep - 2, 0, -1):
        if segment(number).exists():
            os.replace(segment(number), segment(number + 1))
    os.replace(path, segment(1))


def append(path, row: dict, *, max_bytes: int = DEFAULT_MAX_BYTES,
           keep: int = DEFAULT_KEEP_SEGMENTS) -> dict:
    """Append one JSON row, rotating first when it would pass ``max_bytes``.

    Rotation happens **before** the write, so the live file never holds more
    than one row past the bound. A single row larger than ``max_bytes`` is still
    written whole: a split JSON line is unreadable, and a lost stall row is
    worse than an oversized one.

    ``OSError`` propagates: a caller that cannot write the trail must decide
    what to do, and swallowing it would make "the log says nothing" mean both
    "nothing happened" and "the disk refused".
    """
    path = Path(path)
    max_bytes = _positive_int(max_bytes, "max_bytes")
    keep = _positive_int(keep, "keep")
    line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
    size = len(line.encode("utf-8"))
    path.parent.mkdir(parents=True, exist_ok=True)
    rotated = False
    if path.is_file() and path.stat().st_size + size > max_bytes:
        _rotate(path, keep)
        rotated = True
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
    return {"row": row, "rotated": rotated, "bytes": size}


def record(path, *, round_seq, phase: str = "round", result,
           at: str | None = None, max_bytes: int = DEFAULT_MAX_BYTES,
           keep: int = DEFAULT_KEEP_SEGMENTS) -> dict:
    """Append one round row: time, ``round_seq``, phase and the result.

    ``result`` may be a short string, a bool, or a summary dict; a dict is
    reduced by :func:`_safe_value`, so a caller can pass the engine's summary
    without leaking a token or a configuration body into the trail.
    """
    row = {
        "type": ROUND_TYPE,
        "at": at or _now(),
        "pid": os.getpid(),
        "round_seq": _round_seq(round_seq),
        "phase": str(phase or "round"),
        "result": _safe_value(result),
    }
    append(path, row, max_bytes=max_bytes, keep=keep)
    return row


def stop(path, *, round_seq=None, reason: str = "", stalled=(),
         at: str | None = None, max_bytes: int = DEFAULT_MAX_BYTES,
         keep: int = DEFAULT_KEEP_SEGMENTS) -> dict:
    """Record a deliberate stop. Never writes a crash.

    ``stalled`` is passed in, not assumed: a stop where a thread did not return
    is ``result="stalled"``, because the next launcher must not read it as a
    clean shutdown. Only the empty case writes ``"stopped"``.
    """
    names = [str(name) for name in (stalled or ())]
    row = {
        "type": STOP_TYPE,
        "at": at or _now(),
        "round_seq": _round_seq(round_seq),
        "phase": "stopping",
        "result": "stalled" if names else "stopped",
        "reason": engine_stall.scrub(reason),
    }
    if names:
        row["stalled"] = names
    append(path, row, max_bytes=max_bytes, keep=keep)
    return row


def capture_stacks(*, labels: dict | None = None) -> str:
    """Every thread of this process, with names, as one text block.

    Kept as a public name here because the trail's stall row is what a caller
    holds; the dump itself lives in :mod:`super_agent.engine_stall`.
    """
    return engine_stall.capture_stacks(labels=labels)


def stall(path, *, round_seq=None, phase: str = "stall", stalled=(),
          reason: str = "", at: str | None = None, labels: dict | None = None,
          sink=None, max_bytes: int = DEFAULT_MAX_BYTES,
          keep: int = DEFAULT_KEEP_SEGMENTS) -> dict:
    """Capture the stack and write the stall row; never raises.

    ``sink`` replaces the file as destination: it is called with the row (stack
    included) and nothing is written to ``path``. That is the seam a launcher
    uses to push the snapshot elsewhere, and it makes the function testable
    without a file.

    Without a sink a failed write is reported **in the row** (``written=False``),
    not raised: a watchdog that raises while the process is already stuck hides
    the stall it was called to report.
    """
    row = {
        "type": STALL_TYPE,
        "at": at or _now(),
        "round_seq": _round_seq(round_seq),
        "phase": str(phase or "stall"),
        "result": "stalled",
        "reason": engine_stall.scrub(reason),
        "threads": list(dict.fromkeys(t.name for t in threading.enumerate())),
        "stack": capture_stacks(labels=labels),
    }
    names = [str(name) for name in (stalled or ())]
    if names:
        row["stalled"] = names
    if sink is not None:
        sink(row)
        return row
    path = Path(path)
    keep = _positive_int(keep, "keep")
    try:
        stack_path = engine_stall.write_stack(path, row["stack"], keep)
    except OSError as exc:
        row["stack_write_error"] = f"{type(exc).__name__}: {exc}"
    else:
        row["stack_file"] = stack_path.name
    try:
        append(path, row, max_bytes=max_bytes, keep=keep)
    except OSError as exc:
        row["written"] = False
        row["write_error"] = f"{type(exc).__name__}: {exc}"
    return row


def read_rows(path) -> list[dict]:
    """Every parsable row in the live segment; a damaged line is skipped.

    For a person and for :func:`outcome`, not for replay: a half-written line
    after a crash is expected and must not make the whole trail unreadable.
    """
    path = Path(path)
    if not path.is_file():
        return []
    rows: list[dict] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def outcome(rows) -> str:
    """``"running"``, ``"stopped"``, ``"stalled"`` or ``"unknown"``.

    Only an explicit row decides. There is **no** "crashed" branch: a missing
    stop row is not evidence of a crash, and this module must not turn "the
    process exited" into "the process crashed". ``doctor`` owns that judgement,
    with the pid and the health file in hand.
    """
    for row in reversed(list(rows)):
        kind = row.get("type")
        if kind == STOP_TYPE:
            return "stalled" if row.get("result") == "stalled" else "stopped"
        if kind == STALL_TYPE:
            return "stalled"
        if kind == ROUND_TYPE:
            return "running"
    return "unknown"


def is_clean_stop(rows) -> bool:
    """Whether the trail ends in a stop that was not stalled."""
    return outcome(rows) == "stopped"
