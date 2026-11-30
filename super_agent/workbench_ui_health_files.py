"""C2–C4 of ``/health``: sessions, rotations and heartbeats, as rows (#150).

Why this module exists
----------------------
These three share one shape and one failure mode, and both differ from C1's:
each **reads one runtime file into rows**, and each must render a missing file as
「未读到」rather than as a zero (criterion 5). C1 answers a different question —
"is the process running the code it thinks it is" — with comparisons between
fields. Putting the two in one file is how a page module reaches 400 lines with
two subjects inside it, which ``worker.md`` §3.1 refuses.

Three rules, each from a fault that already happened or is one edit away:

**Nothing here writes, and ``rotation.py`` is imported only.** ``collect()`` is
pure (measured: ``rotation.py:132``, no write), and the file is 375 lines — over
target and explicitly untouchable in #150, so its behaviour is reused, not
re-implemented beside it.

**The rotation scan is one pass, not one per key.** ``collect()`` re-reads
``events.jsonl`` per key, so collecting all sessions would re-parse the stream 262
times. One scan finds the keys that actually carry a ``session.rotated`` row
(measured today: 2 of 8410 events), and ``collect`` then runs twice.

**The liveness caveat travels with the answer.** ``sessions.json`` holds
``id``/``updated``/``note`` and is not rewritten when a session ends, so "recently
updated" says nothing about "still running". ``alive_known`` is ``False`` in the
answer itself, not only in the page's footer: a caller that prints just
``rows`` cannot silently imply otherwise.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import rotation, session_events, timefmt, workbench_ui_config

#: The guarded parties whose heartbeat files this page reads. Names, not paths:
#: the directory comes from ``runtime_dirs``, and the file name is the name plus
#: ``.json`` — that is what :func:`super_agent.wss_heartbeat.write_heartbeat`
#: writes, keyed by the threshold table (``heartbeat/<name>.json``).
HEARTBEAT_NAMES = ("decide", "delivery", "supervisor_notice")

#: Seconds between a heartbeat's ``ts`` and "now". A file outlives its writer, so
#: this alone cannot say the writer is alive — that is what ``pid`` is for.
#: One definition, because the row and the page must not round differently.
_HEARTBEAT_DIR = "heartbeat"


# -------------------------------------------------------------------- C2 sessions
def sessions(root: Path, doc: dict, cfg) -> dict:
    """``sessions.json`` as rows, with the liveness caveat carried in the answer."""
    path = workbench_ui_config.runtime_file(root, doc, cfg, "sessions.json")
    if path is None:
        return {"ok": False, "path": "", "rows": [], "total": None,
                "alive_known": False,
                "problem": "找不到 sessions.json（查过声明目录与 data/、state/）：未读到"}
    rel = workbench_ui_config.relative_to_root(path, root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": rel, "rows": [], "total": None,
                "alive_known": False,
                "problem": f"{rel} 读不出：{type(exc).__name__}: {exc}"}
    if not isinstance(raw, dict):
        return {"ok": False, "path": rel, "rows": [], "total": None,
                "alive_known": False, "problem": f"{rel} 顶层不是对象"}
    rows = [_session_row(key, value) for key, value in raw.items()]
    rows.sort(key=lambda row: (row["updated_raw"] == "", _desc(row["updated_raw"]),
                               row["key"]))
    return {"ok": True, "path": rel, "rows": rows, "total": len(rows),
            "alive_known": False, "problem": ""}


def _session_row(key, value) -> dict:
    """One ``sessions.json`` entry, in the three shapes it is written in.

    ``{id, updated, note}`` is the current one; a bare string and a
    ``{session: ...}`` variant are what older writers left behind, and a page that
    crashed on either would hide every other row.
    """
    if isinstance(value, dict):
        sid = str(value.get("id") or value.get("session") or "")
        updated = str(value.get("updated") or "")
        note = str(value.get("note") or "")
    else:
        sid, updated, note = str(value or ""), "", ""
    return {"key": str(key), "sid": sid, "sid8": short_sid(sid),
            "updated": timefmt.local(updated), "updated_raw": updated,
            "note": note}


def short_sid(sid: str) -> str:
    """The first eight characters **after** the ``session_`` prefix.

    Not ``sid[:8]``: every sid starts with the same eight characters, so that
    slice renders ``session_`` on every row — a column that looks populated and
    carries nothing, which is worse than an empty one.
    """
    text = str(sid or "")
    body = text.removeprefix("session_")
    return body[:8]


def _desc(text: str) -> str:
    """Newest-first sort key for ISO stamps, without parsing 262 strings twice.

    ISO-8601 sorts lexicographically, so reversing each character's code point
    reverses the order; the empty string sorts last because it is handled by the
    first tuple element. Digits appear nowhere but the date, so no pair of
    characters inverts into something out of range.
    """
    return "".join(chr(0x10FFFF - ord(ch)) for ch in text)


# ------------------------------------------------------------------- C3 rotations
def rotations(root: Path, doc: dict, cfg) -> dict:
    """One row per key that has a ``session.rotated`` event, via ``rotation.collect``."""
    path = workbench_ui_config.runtime_file(root, doc, cfg, "events.jsonl")
    if path is None:
        return {"ok": False, "path": "", "rows": [], "keys": [], "problem":
                "找不到 events.jsonl（查过声明目录与 data/、state/）：未读到"}
    rel = workbench_ui_config.relative_to_root(path, root)
    try:
        events = session_events.load_events(path)
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": rel, "rows": [], "keys": [],
                "problem": f"{rel} 读不出：{type(exc).__name__}: {exc}"}
    keys = rotation_keys(events)
    rows = [_rotation_row(key, path.parent) for key in keys]
    return {"ok": True, "path": rel, "rows": rows, "problem": "", "keys": keys}


def rotation_keys(events: list[dict]) -> list[str]:
    """Keys carrying a ``session.rotated`` row, in first-seen order, deduplicated."""
    seen: dict[str, None] = {}
    for event in events:
        if event.get("type") != session_events.ROTATED:
            continue
        key = str(event.get("key") or "")
        if key:
            seen.setdefault(key, None)
    return list(seen)


def _rotation_row(key: str, state_root: Path) -> dict:
    """``collect``'s nine fields, or the reason it refused.

    ``RotationIncomplete`` is a refusal with a reason, and the page prints it: a
    row of blanks would read as "rotated, no context recorded", which is a fact
    the stream never asserted.
    """
    try:
        data = rotation.collect(key, state_root=state_root)
    except rotation.RotationIncomplete as exc:
        return {"key": key, "ok": False, "problem": str(exc), "role": "",
                "ordered_at": "", "old_ctx": "", "new_ctx": "",
                "old_session": "", "new_session": ""}
    except (OSError, ValueError) as exc:
        return {"key": key, "ok": False, "problem": f"{type(exc).__name__}: {exc}",
                "role": "", "ordered_at": "", "old_ctx": "", "new_ctx": "",
                "old_session": "", "new_session": ""}
    return {"key": key, "ok": True, "problem": "",
            "role": str(data.get("role") or ""),
            "ordered_at": timefmt.local(data.get("ordered_at")),
            "old_ctx": str(data.get("old_ctx") or ""),
            "new_ctx": str(data.get("new_ctx") or ""),
            "old_session": str(data.get("old_session") or ""),
            "new_session": str(data.get("new_session") or "")}


# ------------------------------------------------------------------ C4 heartbeats
def heartbeats(root: Path, doc: dict, cfg, engine_pid) -> dict:
    """One row per guarded party: when it beat, how long ago, and from which pid.

    ``pid`` different from the engine's is red in the page: a heartbeat is a
    *file*, and a file outlives the process that wrote it, so the age alone
    cannot say whether the writer is the engine this page is describing.
    """
    directory = workbench_ui_config.runtime_dir(root, doc, cfg, _HEARTBEAT_DIR)
    rows = [heartbeat_row(directory, name, engine_pid) for name in HEARTBEAT_NAMES]
    found = [row for row in rows if row["found"]]
    return {"ok": bool(directory) and bool(found), "rows": rows,
            "dir": (workbench_ui_config.relative_to_root(directory, root)
                    if directory else ""),
            "problem": "" if directory else
                       "找不到 heartbeat/ 目录（查过声明目录与 data/、state/）：未读到"}


def heartbeat_row(directory: Path | None, name: str, engine_pid) -> dict:
    """``{name, found, iso, age_s, pid, pid_matches, problem}`` for one party."""
    row = {"name": name, "found": False, "iso": "", "age_s": None, "pid": None,
           "pid_matches": None, "problem": ""}
    if directory is None:
        row["problem"] = "没有 heartbeat/ 目录"
        return row
    try:
        raw = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        row["problem"] = f"没有 {_HEARTBEAT_DIR}/{name}.json"
        return row
    except (OSError, ValueError) as exc:
        row["problem"] = (f"{_HEARTBEAT_DIR}/{name}.json 读不出："
                          f"{type(exc).__name__}: {exc}")
        return row
    if not isinstance(raw, dict):
        row["problem"] = f"{_HEARTBEAT_DIR}/{name}.json 顶层不是对象"
        return row
    row["found"] = True
    row["pid"] = raw.get("pid")
    row["iso"] = str(raw.get("iso") or "")
    row["age_s"] = age_s(raw.get("ts"))
    row["pid_matches"] = (None if engine_pid is None or row["pid"] is None
                          else str(row["pid"]) == str(engine_pid))
    return row


def age_s(ts) -> float | None:
    """Seconds since an epoch stamp, or ``None`` for a value that is not one."""
    if ts is None or ts == "" or isinstance(ts, bool):
        return None
    try:
        moment = float(ts)
    except (TypeError, ValueError):
        return None
    return max(0.0, time.time() - moment)


__all__ = ["HEARTBEAT_NAMES", "age_s", "heartbeat_row", "heartbeats",
           "rotation_keys", "rotations", "sessions", "short_sid"]
