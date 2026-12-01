"""Read a session's ``wire.jsonl`` and answer "did that turn really run?".

Why this module exists (#166)
-----------------------------
These functions used to sit inside :mod:`super_agent.console`, which is a console
-- it resolves a name, calls a bus, prints a line. Probing a file for a prompt id
and then watching that same turn's outcome is a different subject: it takes a
path and a string, returns a tuple, and touches no console state. Keeping it
there meant every change to the receipt logic changed a 1400-line module, and the
console's 5 % cleanup owed on that file had nowhere to land.

The exit codes stay in ``console``: they are the shell's contract with a script,
not this module's. What moves is the reading.

The four states are deliberately kept apart (ISS-35):

* ``confirmed`` -- the prompt line is there and the turn did not die at once;
* ``confirmed_failed`` -- the prompt line is there and ``turn.ended reason=failed``
  followed it (delivered is not the same as executed);
* ``no_wire`` -- no wire at all (the session never wrote one here, or the
  directory is unreadable);
* ``no_prompt`` -- the wire exists but the id never appeared (not woken).

Collapsing the first two is the failure this exists to prevent: a session with
``model.not_configured`` accepts the prompt and kills the turn milliseconds
later, and a check that only looks for the prompt line calls that a success.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import paths as kimi_paths

#: How long to watch for the turn's outcome after the prompt line was found.
#: Measured 2026-11-09: ``turn.prompt`` and ``turn.ended`` are tens of
#: milliseconds apart, so a still-running turn never reaches this window.
OUTCOME_GRACE = 3.0

#: Poll intervals. Small enough that a fast answer costs one read, large enough
#: that a slow one does not spin the disk.
CONFIRM_POLL_INTERVAL = 0.5
OUTCOME_POLL_INTERVAL = 0.25

WIRE_REL = ("agents", "main", "wire.jsonl")


def wire_candidates(sid: str) -> list[Path]:
    """This session's wires, oldest first.

    ``SESS_WIRE_ROOT`` overrides the whole root, because an isolated self-test may
    only point at a directory it made -- no absolute path belongs in this file.
    """
    raw = (os.environ.get("SESS_WIRE_ROOT") or "").strip()
    root = Path(os.path.expanduser(raw)) if raw else kimi_paths.sessions_dir()
    pattern = "*/" + sid + "/" + "/".join(WIRE_REL)
    try:
        return sorted(root.glob(pattern), key=lambda p: p.stat().st_mtime)
    except OSError:
        return []


def scan_wire_for_prompt(wire, prompt_id: str):
    """``(line number, turnId)`` for the last ``turn.prompt`` with this id.

    ``None`` when there is no such line. A truncated half-line or a corrupt one
    is skipped rather than raised: the question is "is this line here", and a
    line that does not parse could never match.

    The last match wins, not the first: a session can be sent the same prompt id
    twice (the id is an idempotency key, not a uniqueness guarantee), and the
    turn that matters is the newest one.
    """
    hit = None
    try:
        with open(wire, "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                if prompt_id not in line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") != "turn.prompt":
                    continue
                if rec.get("promptId") != prompt_id:
                    continue
                hit = (lineno, rec.get("turnId"))
    except OSError:
        return None
    return hit


def scan_turn_outcome(wire, start_line: int, turn_id):
    """``("ended", reason, error)`` / ``("started", None, {})`` / ``None``.

    Only lines after ``start_line`` are read, so the previous turn's end cannot
    be mistaken for this one's.

    ``turn.prompt`` proves the line reached the wire, not that the turn ran:
    measured 2026-11-09, a watch session had its prompt on line 8 and
    ``turn.ended reason=failed [model.not_configured]`` on line 18.
    """
    seen_start = False
    try:
        with open(wire, "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                if lineno <= start_line:
                    continue
                if "turn.started" not in line and "turn.ended" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                kind = rec.get("type")
                if turn_id is not None and str(rec.get("turnId")) != str(turn_id):
                    continue
                if kind == "agent.turn.started":
                    seen_start = True
                    continue
                if kind == "turn.ended":
                    return ("ended", rec.get("reason"), rec.get("error") or {})
    except OSError:
        return None
    return ("started", None, {}) if seen_start else None


def confirm_delivery(sid: str, prompt_id: str, timeout: float, grace=None):
    """Observe, after sending, whether that prompt id landed and what happened.

    **Never resends.** Delivery is at-most-once; this is the independent look
    that ISS-35 asks for, and a caller that treats "not found" as "retry" would
    turn one lost confirmation into two turns.

    Returns ``(verdict, info)`` where ``info`` carries ``elapsed`` and, when a
    wire was found, ``wire`` / ``line`` / ``turn_id`` / ``turn_reason``.
    """
    started = time.time()
    deadline = started + max(0.0, timeout)
    grace = OUTCOME_GRACE if grace is None else grace
    hit_wire = None
    hit_line = None
    hit_turn = None
    while True:
        for wire in reversed(wire_candidates(sid)):
            hit = scan_wire_for_prompt(wire, prompt_id)
            if hit:
                hit_wire, hit_line, hit_turn = wire, hit[0], hit[1]
                break
        if hit_wire is not None or time.time() >= deadline:
            break
        time.sleep(CONFIRM_POLL_INTERVAL)
    if hit_wire is None:
        if not wire_candidates(sid):
            return ("no_wire", {"elapsed": round(time.time() - started, 1)})
        return ("no_prompt", {"elapsed": round(time.time() - started, 1)})

    info = {"wire": str(hit_wire), "line": hit_line, "turn_id": hit_turn}
    # Seeing the start is not the answer: the failure case writes its
    # ``turn.ended`` right behind it, so wait the short grace out either way.
    stop = time.time() + max(0.0, grace)
    outcome = None
    while True:
        outcome = scan_turn_outcome(hit_wire, hit_line, hit_turn)
        if outcome is not None and outcome[0] == "ended":
            break
        if time.time() >= stop:
            break
        time.sleep(OUTCOME_POLL_INTERVAL)
    info["elapsed"] = round(time.time() - started, 1)
    if outcome is None:
        info["turn_reason"] = "pending"
        return ("confirmed", info)
    kind, reason, error = outcome
    info["turn_reason"] = reason or "pending"
    if kind == "ended" and reason == "failed":
        info["error_code"] = str((error or {}).get("code") or "")
        info["error_message"] = str((error or {}).get("message") or "")
        return ("confirmed_failed", info)
    return ("confirmed", info)
