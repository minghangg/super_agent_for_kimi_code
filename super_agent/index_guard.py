"""Why ``index.json`` could not be read, and what may be done about it (#213).

``index.json`` holds the assignments and the release ledger, and the event log
cannot rebuild either. Two faults with nothing in common used to share one
treatment:

* the file is **content-broken** (a torn write leaves a truncated JSON);
* the file is **momentarily locked** (Windows raises ``PermissionError`` while
  another process holds it open).

The first is a loss and must be preserved byte for byte; the second is a wait
and must not touch the file at all. #78 moved any unreadable file aside - so a
half-second lock on a healthy 338-assignment index deleted it, and the engine
then wrote a fresh skeleton in its place.

:func:`read` draws that line. A transient lock is retried a few times and, if
it keeps failing, reported as *live*: the path is left alone and every writer
stays refused through :class:`super_agent.store.IndexRefused`. Only a parse
failure is a corruption, and only a corruption is quarantined.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

#: The file is not there: a fresh root, not a fault on its own.
MISSING = "missing"
#: The OS refused the read for now (``PermissionError`` and friends): retry.
TRANSIENT = "transient"
#: The bytes are not a JSON object: the file is damaged, not busy.
CORRUPT = "corrupt"

#: Attempts for a transient refusal, and the gap between them. Three tries over
#: roughly 0.4 s clears the measured contention (a launcher holding the file
#: across one round boundary, #213); a longer wait buys nothing because the
#: caller keeps the fault visible either way.
ATTEMPTS = 3
DELAY_S = 0.2


def skeleton() -> dict:
    """The empty index every reader falls back to.

    One definition: the round, the exit flush and the fault paths all hand the
    engine the same shape, so a rebuild cannot differ from a fresh start.
    """
    return {"version": 1, "meta": {}, "issues": {}, "assignments": {}}


def classify(exc: BaseException) -> str:
    """Which of the three kinds ``exc`` belongs to.

    ``FileNotFoundError`` is ``MISSING`` (a fresh root), a bare
    ``OSError``/``PermissionError`` is ``TRANSIENT`` (the file may be fine), and
    ``ValueError`` - what ``json.loads`` raises - is ``CORRUPT``.
    """
    if isinstance(exc, FileNotFoundError):
        return MISSING
    if isinstance(exc, ValueError):
        return CORRUPT
    if isinstance(exc, OSError):
        return TRANSIENT
    return CORRUPT


def kept_copies(path: Path) -> list[Path]:
    """Quarantined siblings of ``path``, oldest first."""
    return sorted(Path(path).parent.glob(Path(path).name + ".corrupt.*"))


def kept_copy_problem(path: Path) -> str:
    """Why a *missing* ``index.json`` is still a fault, or ``""``.

    Quarantine moves the file aside, so the next process sees the fresh-root
    case and would write an empty index over what the kept copy holds.
    """
    path = Path(path)
    kept = kept_copies(path)
    if not kept:
        return ""
    return (f"index.json is missing but {kept[-1].name} is kept beside it: "
            "a previous process moved an unreadable index aside. Restore "
            "that copy (or a backup) as index.json, or accept the empty "
            "index explicitly")


def read(path: Path, *, attempts: int = ATTEMPTS, delay_s: float = DELAY_S,
         sleep=time.sleep) -> tuple[dict | None, str, str]:
    """Read the index, retrying a transient refusal.

    Returns ``(data, kind, error)``: ``data`` is the parsed file (``{}`` is a
    legal, empty index) or ``None`` with ``kind`` naming why. A transient fault
    that survives every attempt is reported with its **last** error, so the
    health line names what the OS actually refused.
    """
    path = Path(path)
    error = ""
    for attempt in range(max(1, int(attempts))):
        try:
            return json.loads(path.read_text(encoding="utf-8")), "", ""
        except FileNotFoundError:
            return None, MISSING, ""
        except ValueError as exc:
            return None, CORRUPT, f"{type(exc).__name__}: {exc}"
        except OSError as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < max(1, int(attempts)):
                sleep(delay_s)
    return None, TRANSIENT, error


def problem(path: Path, *, attempts: int = ATTEMPTS, delay_s: float = DELAY_S,
            sleep=time.sleep) -> str:
    """Why ``path`` cannot be trusted right now, or ``""`` when it can.

    Pure read: no write, no quarantine. Mirrors ``Store.cursor_problem`` so the
    two faults are reported the same way.
    """
    data, kind, error = read(path, attempts=attempts, delay_s=delay_s, sleep=sleep)
    if kind == MISSING:
        return kept_copy_problem(path)
    if kind:
        return error
    if not isinstance(data, dict):
        return f"top-level is {type(data).__name__}, not an object"
    return ""


__all__ = [
    "ATTEMPTS",
    "CORRUPT",
    "DELAY_S",
    "MISSING",
    "TRANSIENT",
    "classify",
    "kept_copies",
    "kept_copy_problem",
    "problem",
    "read",
    "skeleton",
]
