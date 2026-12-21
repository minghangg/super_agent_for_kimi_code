"""The engine's read side of the session stream, per round.

Six readers, all answering from the same two declared sources - the lifecycle
``events.jsonl`` and ``sessions.json`` - and each answered **once per round**
because a bind, a release or an archive performed during the round must be
visible to the next one and not to this one.

The decisions live in :mod:`engine_parts.session_truth`; this module owns only
the per-round application: resolving the declared paths, the cache key, the
degraded flag, the error string and the one event row. That separation is why
"what is the truth" and "how it is remembered for a round" can be read apart.

Input: the host (``Engine``, for its config, store and two cache slots) and a
``now`` callable. Output: ``(events, sessions)``, ``(rows, missing)``, the fault
sentence (``""`` when none), ``(map, problem)``, or a replayed state. Failure: a
missing stream is a configured state and answers quietly; a **declared** stream
that cannot be read is the fault and is reported, never folded into an empty
answer.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .. import session_events
from . import session_truth as session_truth_mod


def resolve_paths(host) -> tuple[Path, Path]:
    """``(events, sessions)`` as the config declares them, or a raise.

    The decision (and why nothing is guessed from the working directory) lives
    in :func:`engine_parts.session_truth.resolve_paths`.
    """
    return session_truth_mod.resolve_paths(host.cfg)


def archived_stream(host):
    """``(events, missing)`` from the lifecycle stream; see session_truth."""
    events_path, _sessions = host._session_stream()
    return session_events.read_stream(events_path)


def replay_sessions(host, at: str | None = None) -> dict:
    """``sid -> (role, issue, assignment, profile)`` as of ``at``. Read-only."""
    events_path, _sessions_path = host._session_stream()
    return session_truth_mod.replay_as_of(events_path, at)


def reconcile_sessions(host, at: str | None = None,
                       server_sids: set[str] | None = None) -> dict:
    """Three-way: replay x ``sessions.json`` x live server. Read-only."""
    events_path, sessions_path = host._session_stream()
    return session_events.reconcile(events_path, sessions_path, server_sids, at)


def note_stream_state(host, now: Callable[[], str]) -> str:
    """Apply :func:`engine_parts.session_truth.stream_fault` to this round.

    The decision (missing vs undecodable, and why they differ) lives in the
    module; this function only applies it, because the effect - one degraded
    flag, one error string, one event row - is host state.
    """
    try:
        events, _sessions = host._session_stream()
    except session_events.SessionStreamNotConfigured:
        return ""
    fault = session_truth_mod.stream_fault(events, now())
    if fault is None:
        return ""
    host.degraded = True
    host._stream_error = fault["error"]
    host.store.log_event(fault["row"])
    return host._stream_error


def session_map(host, path: Path | None = None) -> tuple[dict, str]:
    """``(map, problem)`` for ``sessions.json``, cached per round.

    The read and its "problem is returned, never swallowed" rule live in
    :func:`engine_parts.session_truth.read_session_map`. Caching by
    ``(path, mtime_ns, size)`` lives here because it is per-round host state.
    """
    if path is None:
        try:
            path = host._session_stream()[1]
        except Exception:  # noqa: BLE001  undeclared stream = no session truth
            # Nothing declared is the configured state, not a fault: the same
            # answer the inline readers gave (#79). A *declared* path that
            # cannot be read is the fault, reported by the reader.
            return {}, ""
    path = Path(path)
    try:
        stat = path.stat()
        stamp = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = (str(path), 0, 0)
    cache = getattr(host, "_session_map_cache", None)
    if cache is not None and cache[0] == stamp:
        return dict(cache[1]), cache[2]
    data, problem = session_truth_mod.read_session_map(path)
    host._session_map_cache = (stamp, dict(data), problem)
    return data, problem


def session_state(host) -> dict:
    """Replayed lifecycle state, cached for the round.

    :func:`engine_parts.session_truth.replay_state` answers ``{}`` on a broken
    stream so "cannot tell" never becomes a new way to fail closed on a healthy
    thread.
    """
    if host._session_state_cache is None:
        try:
            path, _sessions = host._session_stream()
        except Exception:  # noqa: BLE001  undeclared stream = no session truth
            host._session_state_cache = {}
            return host._session_state_cache
        host._session_state_cache = session_truth_mod.replay_state(path)
    return host._session_state_cache


__all__ = ["archived_stream", "note_stream_state", "reconcile_sessions",
           "replay_sessions", "resolve_paths", "session_map", "session_state"]
