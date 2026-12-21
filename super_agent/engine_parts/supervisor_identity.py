"""Resolve the supervisor session and report an unusable id once.

Input: explicit config, session-map and warning seams. Output: a session id or
``""``. Failure: an undeclared stream means no configured supervisor; an
unreadable map is logged and returns no identity. The engine owns caches and
I/O; this module owns key order and malformed-id reporting.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import retry as retry_mod

SUPERVISOR_SID_MALFORMED_ROW = "engine.supervisor_sid_malformed"


@dataclass(frozen=True)
class SupervisorIdentityContext:
    """The call-time readers and sinks used by supervisor identity lookup."""

    cfg: dict
    resolve_sessions: Callable[[dict], object]
    session_map: Callable[..., tuple[dict, str]]
    note_malformed: Callable[[dict | None, str], None]
    log_event: Callable[[dict], None]
    now: Callable[[], str]


def note_malformed(store, index: dict | None, sid: str, *, full_sid,
                   tail, now: Callable[[], str]) -> None:
    """Warn once without copying the possibly live sid into the event log."""
    if not retry_mod.malformed_sid(
            index, sid, full_sid=full_sid, row=SUPERVISOR_SID_MALFORMED_ROW,
            now=now(), tail=tail):
        return
    store.log_event({
        "type": SUPERVISOR_SID_MALFORMED_ROW, "at": now(),
        "sid_len": len(sid),
        "detail": "engine.supervisor_sid is not a full session UUID; "
                  "every frame to the supervisor will be refused",
        "level": "warn", "consumers": ["doctor"]})


def supervisor_sid(ctx: SupervisorIdentityContext,
                   index: dict | None = None) -> str:
    """Resolve the configured sid first, then the configured key order."""
    engine_cfg = ctx.cfg.get("engine") or {}
    sid = str(engine_cfg.get("supervisor_sid") or "").strip()
    if sid:
        ctx.note_malformed(index, sid)
        return sid
    keys = engine_cfg.get("supervisor_keys") or ["supervisor"]
    if not isinstance(keys, (list, tuple)):
        keys = [keys]
    try:
        path = ctx.resolve_sessions(ctx.cfg)
    except OSError:
        return ""
    data, problem = ctx.session_map(path)
    if problem:
        ctx.log_event({"type": "session_map.unreadable", "at": ctx.now(),
                       "where": "_supervisor_sid", "detail": problem})
        return ""
    for key_name in keys:
        entry = data.get(str(key_name))
        if isinstance(entry, dict):
            found = str(entry.get("id") or entry.get("session") or "")
        else:
            found = str(entry or "")
        if found:
            ctx.note_malformed(index, found)
            return found
    return ""


__all__ = ["SUPERVISOR_SID_MALFORMED_ROW", "SupervisorIdentityContext",
           "note_malformed", "supervisor_sid"]
