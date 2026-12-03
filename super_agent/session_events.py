"""Session-truth replay: read the workbench's lifecycle event stream.

Two event streams exist and they are deliberately **not** the same file:

* ``<lwa>/state/events.jsonl`` -- written only by ``tools/sess_events.py:emit``.
  It is the source of truth for *who held which session when*: session created,
  key changed (a role was pointed at a new sid), rotated (blood swap), archived,
  restored, profile changed, issue bound.
* ``<state_dir>/events.jsonl`` -- written by ``Store.log_event``. These are the
  engine's own run events (``run.started`` ...). They say nothing about sessions.

This module only *reads* the first stream (no copy, no double write). ``replay``
rebuilds the ``sid -> (role, issue, assignment, profile)`` map as of an instant,
and ``reconcile`` compares that map with the flat ``sessions.json`` ledger and
with what the server actually has live.

Path resolution, in order (first hit wins):

1. a path the caller passes explicitly;
2. ``$SESS_EVENTS_STATE_DIR/events.jsonl`` (same env var the writer uses);
3. ``engine.session_state_dir`` -- the declared session root;
4. ``engine.session_events_path`` from the config;
5. ``$LWA_STATE_DIR/events.jsonl``.

Five levels, and **no guessing**: this module never derives a location from the
working directory. When none of the five applies it raises
:class:`SessionStreamNotConfigured` instead of returning a plausible-looking
path. A declared path that does not exist is not an error here either - the
caller that needs rows asks :func:`read_stream`, which reports ``missing`` so
the engine can fail closed (degraded, event, health) rather than run a round
on an empty stream.

Nothing here writes: replay is read-only, and no file is created on import.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

EVENTS_NAME = "events.jsonl"
ENV_STATE_DIR = "SESS_EVENTS_STATE_DIR"
ENV_LWA_STATE = "LWA_STATE_DIR"

# Event types this module understands. An unknown type is carried through as a
# no-op instead of failing: a newer writer must never break an older reader.
CREATED = "session.created"
KEY_CHANGED = "session.key_changed"
ROTATED, ARCHIVED = "session.rotated", "session.archived"
RESTORED = "session.restored"
PROFILE_CHANGED = "session.profile_changed"
BOUND, UNBOUND = "session.bound", "session.unbound"
LOG_ROTATED = "event.log.rotated"   # #160 轮转标记：记账，不是生命周期事件
KNOWN_TYPES = (CREATED, KEY_CHANGED, ROTATED, ARCHIVED, RESTORED,
               PROFILE_CHANGED, BOUND, UNBOUND)


class SessionStreamNotConfigured(FileNotFoundError):
    """No level of the resolution chain applies.

    A ``FileNotFoundError`` so callers that already guard with ``OSError`` keep
    their behaviour; the name says *why* nothing was found (nothing declared),
    which is a configuration fault, not a missing file.
    """


def _engine_cfg(cfg: dict | None) -> dict:
    return (cfg or {}).get("engine") or {}


def resolve_session_root(cfg: dict | None = None) -> Path:
    """The session root: the one directory that holds the whole session state.

    ``engine.session_state_dir`` is the declared root and wins. Otherwise the
    root is inferred from the resolved stream's parent, because the other files
    of this root (``sessions.json``, ``issue_sessions.json``, ``ledger.jsonl``)
    are written beside ``events.jsonl`` by one writer.
    """
    declared = str(_engine_cfg(cfg).get("session_state_dir") or "").strip()
    if declared:
        return Path(os.path.expanduser(declared)).resolve()
    return resolve_events_path(cfg).parent


def resolve_events_path(cfg: dict | None = None, explicit: str | None = None) -> Path:
    """Locate the workbench lifecycle stream (see the module docstring).

    Raises :class:`SessionStreamNotConfigured` when none of the five levels
    applies. That is the point of this function after ISS-79: a path is only
    ever *declared* or *handed in*, never guessed from the working directory.
    """
    if explicit:
        return Path(os.path.expanduser(str(explicit))).resolve()
    env = (os.environ.get(ENV_STATE_DIR) or "").strip()
    if env:
        return (Path(os.path.expanduser(env)) / EVENTS_NAME).resolve()
    declared = str(_engine_cfg(cfg).get("session_state_dir") or "").strip()
    if declared:
        return Path(os.path.expanduser(declared)).resolve() / EVENTS_NAME
    configured = str(_engine_cfg(cfg).get("session_events_path") or "").strip()
    if configured:
        return Path(os.path.expanduser(configured)).resolve()
    lwa = (os.environ.get(ENV_LWA_STATE) or "").strip()
    if lwa:
        return (Path(os.path.expanduser(lwa)) / EVENTS_NAME).resolve()
    raise SessionStreamNotConfigured(
        f"no session stream configured: set engine.session_state_dir, "
        f"engine.session_events_path, ${ENV_STATE_DIR} or ${ENV_LWA_STATE} "
        f"(this reader no longer guesses from the working directory)")


def resolve_sessions_path(cfg: dict | None = None, explicit: str | None = None) -> Path:
    """Locate ``state/sessions.json`` next to the event stream by default."""
    if explicit:
        return Path(os.path.expanduser(str(explicit))).resolve()
    return resolve_session_root(cfg) / "sessions.json"


class StreamUnreadable(ValueError):
    """A segment exists but its bytes are not UTF-8.

    Two realistic causes: the writer was cut off mid-line, or an editor saved
    the file as GBK/ANSI on a Chinese Windows. It is **not** a missing stream -
    the caller must say which one it saw, because the operator either restores
    a file or fixes an encoding, and the two answers differ.

    A ``ValueError`` for the same reason ``SessionStreamNotConfigured`` is a
    ``FileNotFoundError``: callers that already guard with ``ValueError`` (the
    per-line JSON parse) keep their behaviour.
    """


def _read_jsonl(path: Path) -> list[dict]:
    """Rows of one segment. An unreadable segment raises; it is not an empty file."""
    rows: list[dict] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("type") != LOG_ROTATED:
                    rows.append(rec)
    except UnicodeDecodeError as exc:
        # Decoding happens while the file is iterated, so the failure surfaces
        # mid-loop. Name the segment and the codec reason: "unreadable" alone
        # would leave the operator guessing between a truncated write and a
        # re-saved encoding.
        raise StreamUnreadable(
            f"{path.name}: {type(exc).__name__}: {exc}") from exc
    return rows


def segments(path: Path) -> list[Path]:
    """Current file and every numeric rotation, oldest evidence included."""
    out = [path] if path.is_file() else []
    rotated = []
    for candidate in path.parent.glob(path.name + ".*"):
        suffix = candidate.name[len(path.name) + 1:]
        if suffix.isdigit() and candidate.is_file():
            rotated.append((int(suffix), candidate))
    out.extend(candidate for _number, candidate in sorted(rotated))
    return out


def read_stream(path: Path) -> tuple[list[dict], bool]:
    """All segments plus a ``missing`` flag for the caller that must fail closed.

    ``missing`` is true only when **no** segment exists: a stream whose current
    file was just rotated away still has data in ``.1``, and calling that
    "missing" would degrade a healthy engine once per rotation.

    This is the pair the two silent points of ISS-79 needed. ``segments`` was
    the first (an absent file yields ``[]``, so the read loop never ran), and
    the ``except OSError: return []`` that used to live in the reader was the
    second: fixing only one of them still produced a silent empty stream.
    """
    found = segments(path)
    if not found:
        return [], True
    rows: list[dict] = []
    for seg in found:
        rows.extend(_read_jsonl(seg))

    def order(rec: dict) -> tuple:
        """Numbered rows in ``seq`` order, then the rest by ``at`` (#196 r3).

        ``store.log_event`` (114 call sites) never writes ``seq``; treating that
        as ``0`` moved a later ``session.unbound`` ahead of the
        ``session.bound`` it ends, so the bind re-applied over it and the
        unbind read as never having happened.
        """
        try:
            seq = int(rec.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        at = str(rec.get("at") or "")
        return (0, seq, at) if seq else (1, 0, at)

    rows.sort(key=order)
    return rows, False


def load_events(path: Path) -> list[dict]:
    """All segments, ordered by seq (missing seq sorts first, then ``at``).

    A missing stream yields ``[]`` here for compatibility with the read-only
    callers; anyone who must *tell* missing from empty asks :func:`read_stream`.
    """
    return read_stream(path)[0]



def _parse_at(text: str) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp


def replay(events: list[dict], at: str | datetime | None = None) -> dict:
    """Rebuild the session picture as of ``at`` (inclusive), by replaying events.

    Returns ``{"sessions": {sid: {...}}, "keys": {key: sid}, "released": set(),
    "at": ..., "applied": n, "skipped": n}``. ``at=None`` means "as of the
    newest event". A record without a parsable ``at`` is applied only when
    ``at`` is None.

    ``keys`` is the *key-driven* view: it only knows the keys a key event
    mentioned. That is why a session bound by ``session.bound`` can be missing
    from it - see :func:`active_keys`, which unions in the session-level
    bindings that ``sessions[sid]["key"]`` records.

    ``released`` holds keys whose release event (``key_changed`` with no
    ``sid``) has not been undone by a later bind/rotate. It exists so
    :func:`active_keys` can tell "this key was deliberately handed back" apart
    from "this key is still live and the key map simply never saw it".
    """
    cutoff = _parse_at(at) if isinstance(at, str) else at
    sessions: dict[str, dict] = {}
    keys: dict[str, str] = {}
    released: set[str] = set()
    applied = skipped = 0

    def rec_for(sid: str) -> dict:
        return sessions.setdefault(sid, {"sid": sid, "role": "", "issue": None,
                                         "assignment": "", "profile": {},
                                         "archived": False, "key": "",
                                         "created_key": "", "at": ""})

    for event in events:
        stamp = _parse_at(event.get("at") or "")
        if cutoff is not None:
            if stamp is None or stamp > cutoff:
                skipped += 1
                continue
        applied += 1
        kind = str(event.get("type") or "")
        sid = str(event.get("sid") or "")
        key = str(event.get("key") or "")
        if kind == CREATED:
            if sid:
                rec = rec_for(sid)
                rec["archived"] = False
                if key:
                    # `key` on a create event is the session's **name**, not a
                    # ledger key: sessions.json has no such entry, and treating
                    # it as one would make every fresh session look like drift.
                    rec["key"] = key
                    rec["created_key"] = key
                    rec["name"] = key
                    rec["name_only"] = True
        elif kind == KEY_CHANGED:
            if key:
                if sid:
                    keys[key] = sid
                    rec_for(sid).pop("name_only", None)
                    rec_for(sid)["key"] = key
                    released.discard(key)
                else:
                    keys.pop(key, None)          # rm: the key is released
                    released.add(key)
        elif kind == ROTATED:
            from_sid, to_sid = str(event.get("from_sid") or ""), str(event.get("to_sid") or "")
            if key and to_sid:
                keys[key] = to_sid
                rec_for(to_sid).pop("name_only", None)
                rec_for(to_sid)["key"] = key
                released.discard(key)
            if from_sid:
                rec_for(from_sid)["superseded_by"] = to_sid
        elif kind == ARCHIVED:
            if sid:
                rec_for(sid)["archived"] = True
        elif kind == RESTORED:
            if sid:
                rec_for(sid)["archived"] = False
        elif kind == PROFILE_CHANGED:
            profile = event.get("profile")
            if sid and isinstance(profile, dict):
                rec_for(sid)["profile"].update(profile)
        elif kind == BOUND:
            if sid:
                rec = rec_for(sid)
                rec.pop("name_only", None)
                rec.pop("unbound", None)   # a re-bind is a fresh claim (#196)
                if event.get("role"):
                    rec["role"] = str(event["role"])
                if event.get("issue") is not None:
                    rec["issue"] = event["issue"]
                    rec["assignment"] = rec["assignment"] or f"#{event['issue']}"
                if key:
                    # A bind is a *claim* on the key, so a session-level binding
                    # must also become visible in the key map - otherwise the
                    # key is never re-added after a release.
                    rec["assignment"] = key
                    rec["key"] = key
                    released.discard(key)
        elif kind == UNBOUND and sid:
            # The claim ended, the session did not: role/issue stay as the
            # audit, and a later BOUND undoes this (#196).
            rec_for(sid)["unbound"] = True
        else:
            continue
        # role travels on several event types; the newest non-empty wins.
        if sid and event.get("role"):
            rec_for(sid)["role"] = str(event["role"])
        if sid:
            rec_for(sid)["at"] = str(event.get("at") or rec_for(sid)["at"])
    return {"sessions": sessions, "keys": keys, "released": released, "at": at,
            "applied": applied, "skipped": skipped}


def active_keys(state: dict) -> dict:
    """``key -> sid`` for keys that are live right now.

    Two sources, unioned: the key map built from key events, and the
    session-level ``key`` recorded by ``session.bound``. Only the second one is
    complete for bind-driven workflows - a bound session never appears in the
    key map, which is how this reader used to lose 19 of 27 live bindings.

    Exclusion order matters and is deliberate:

    * keys whose ``sid`` is archived are dropped;
    * session-level bindings whose key was explicitly *released* are dropped
      (the key was handed back, the session record still holds its name);
    * the key map wins when both sources mention the same key.
    """
    sessions = state.get("sessions") or {}
    released = set(state.get("released") or ())
    out = {}
    for key, sid in (state.get("keys") or {}).items():
        rec = sessions.get(sid) or {}
        if rec.get("archived"):
            continue
        out[key] = sid
    for sid, rec in sessions.items():
        key = str(rec.get("key") or "")
        if not key or key in out or key in released or rec.get("archived"):
            continue
        if rec.get("name_only"):
            # The key came from ``session.created``, i.e. it is the session's
            # *name*, not a thread binding. Those sessions take no part in the
            # thread view (no role, no issue): including them would invent a
            # binding that was never made.
            continue
        out[key] = sid
    return out


def read_sessions_ledger(path: Path) -> tuple[dict, str]:
    """``(ledger, problem)`` -- see :func:`session_map_io.read_ledger`."""
    from . import session_map_io

    return session_map_io.read_ledger(path)


def parse_server_list(path: Path) -> set[str]:
    """Live sids from a saved copy of ``sess.py list --json`` output."""
    try:
        return parse_sids(path.read_text(encoding="utf-8"))
    except OSError:
        return set()


def parse_sids(text: str) -> set[str]:
    """Live sids from JSON (array / envelope / objects) or plain text lines.

    Plain text is ``sess.py list`` shape: the first token of each line.
    """
    text = (text or "").strip()
    if not text:
        return set()
    if text[0] in "[{":
        try:
            return _sids_from_doc(json.loads(text))
        except ValueError:
            pass
    sids = set()
    for line in text.splitlines():
        token = line.strip().split(" ")[0].strip()
        if token.startswith("session_") or token.startswith("sess_"):
            sids.add(token)
    return sids


def _sids_from_doc(doc) -> set[str]:
    out: set[str] = set()

    def walk(node):
        if isinstance(node, str):
            if node.startswith("session_") or node.startswith("sess_"):
                out.add(node)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if isinstance(node, dict):
            if "id" in node and isinstance(node["id"], str):
                out.add(node["id"])
                return
            for key in ("data", "items", "sessions"):
                if key in node:
                    walk(node[key])
            return
    walk(doc)
    return out


def reconcile(events_path: Path, sessions_path: Path,
              server_sids: set[str] | None, at: str | None = None) -> dict:
    """Three-way comparison: replay × sessions.json × live server.

    A **non-empty diff** means the three views disagree and the caller must exit
    non-zero. ``server_sids is None`` means the third source was not supplied --
    that is reported separately (exit 2), never silently treated as agreement.
    """
    events = load_events(events_path)
    state = replay(events, at)
    by_key = active_keys(state)
    archived = {sid for sid, rec in (state.get("sessions") or {}).items()
                if rec.get("archived")}
    ledger, ledger_error = read_sessions_ledger(sessions_path)

    # A live binding the flat ledger does not list is a **known gap**, not
    # drift: ``sessions.json`` is written by the session tools and only ever
    # covers a subset (it predates bind-driven workers). Reporting it as DRIFT
    # would make a correct fix look broken, so it is split out into its own
    # section and printed as a NOTE - visible, never silently dropped, and
    # never a reason to fail the check.
    keys_only_in_stream = sorted(set(by_key) - set(ledger))
    ledger_keys_all = set(ledger)
    keys_missing_in_events = sorted(ledger_keys_all - set(by_key))
    key_sid_mismatch = sorted(k for k in ledger_keys_all & set(by_key)
                              if ledger[k] != by_key[k])

    # A ledger sid the events never mention is drift too: the flat file claims
    # a session the lifecycle stream has no record of.
    known_sids = set((state.get("sessions") or {}))
    ledger_unknown_sid = sorted(k for k, sid in ledger.items() if sid not in known_sids)

    ledger_not_live: list[dict] = []
    live_unclaimed: list[str] = []
    if server_sids is not None:
        for key, sid in sorted(ledger.items()):
            if sid in archived:
                continue                      # archived on purpose: not expected live
            if sid not in server_sids:
                ledger_not_live.append({"key": key, "sid": sid})
        claimed = set(ledger.values()) | set(by_key.values())
        live_unclaimed = sorted(server_sids - claimed)

    diff_keys = {
        "keys_missing_in_events": keys_missing_in_events,
        "key_sid_mismatch": key_sid_mismatch,
        "ledger_unknown_sid": ledger_unknown_sid,
        "ledger_sid_not_live": ledger_not_live,
    }
    non_empty = [name for name, val in diff_keys.items() if val]
    return {
        "events_path": str(events_path),
        "sessions_path": str(sessions_path),
        "at": at,
        "server_supplied": server_sids is not None,
        "sizes": {"events_keys": len(by_key), "ledger_keys": len(ledger),
                  "server_live": len(server_sids) if server_sids is not None else None},
        "events_keys": by_key,
        "ledger_keys": ledger,
        "keys_only_in_stream": keys_only_in_stream,
        "live_unclaimed": live_unclaimed,
        "diff": diff_keys,
        "diff_non_empty": non_empty,
        "ledger_error": ledger_error,
        # An unreadable ledger is not agreement: it is a run whose ledger could
        # not be seen. Reporting ``ok`` there is the silent-error shape #129
        # exists to remove, just pointing the other way (#129 QA 7145879381).
        "ok": not non_empty and server_sids is not None and not ledger_error,
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
