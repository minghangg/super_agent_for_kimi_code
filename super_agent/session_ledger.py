"""Write side of the session state the issue CLI shares with the engine.

Not the same module as ``sessions_ledger.py`` (the ``sessions.json`` ledger CLI
copied from the workbench). The two symbol sets do not overlap --
``sessions_ledger`` has ``cmd_set``/``cmd_archive``/``cmd_retire``, this one has
``sid_problem``/``root``/``sessions_path`` -- so importing the wrong one fails
loudly at the call instead of writing in the wrong place.

``bind`` records which session works on which issue, ``close`` archives those
sessions, and ``comment`` keeps the ledger row. All three write into the **same
session root the engine reads**: ``issue_sessions.json`` sits beside
``sessions.json``, and that root is resolved by
:func:`super_agent.session_events.resolve_session_root` -- the one function the
engine itself uses. Writes go through :mod:`super_agent.session_broker` (#129);
the engine reads back through the same broker.

Writing through a second resolution chain is how a binding lands where the
engine never looks, and the symptom is silence: ``assignment.unmatched``, no
delivery recorded, no reminder to anyone (#92). So this module has no path
logic of its own; every function here calls ``session_events`` and nothing
else.

The event stream is written by ``emit`` with the same payload whitelist the
workbench writer enforces (scalars only, ``seq`` assigned under a file lock).
A second writer that formats the same file differently would make ``replay``
skip rows; the payload check here is what keeps the two writers compatible
without copying the whole reader.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

from . import ledger_split, log_rotate, session_events

EVENTS_NAME = "events.jsonl"
ISSUE_SESSIONS_NAME = "issue_sessions.json"
LEDGER_NAME = "ledger.jsonl"
LOCK_NAME = "events.lock"
LOCK_TIMEOUT_S = 15.0
MAX_EVENT_LINES = 10_000

# The one shape a session id may have. Same pattern as
# ``engine.SID_RE`` and the workbench writer; a truncated id can never be
# delivered to, so it must not enter the ledger either.
FULL_SID_RE = re.compile(
    r"^session_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE)
SID_SHAPE_HINT = "session_<8>-<4>-<4>-<4>-<12>（小写十六进制 UUID，共 44 字符）"

PAYLOAD_KEYS = ("seq", "at", "type", "sid", "role", "issue", "assignment",
                "profile", "from_sid", "to_sid", "key")


class SessionLedgerError(RuntimeError):
    """The session root is not configured, or the write was refused."""


def sid_problem(sid) -> str:
    """``""`` when ``sid`` has the full shape, else why it does not."""
    text = str(sid or "")
    if FULL_SID_RE.match(text):
        return ""
    return (f"收到的值：{text!r}（{len(text)} 字符）；期望形态：{SID_SHAPE_HINT}")


def root(cfg: dict | None = None) -> Path:
    """The session root, resolved exactly as the engine resolves it.

    ``cfg=None`` means "build the one config the one way": ``agent_config``
    overrides merged over the public defaults by ``config.load``. A caller that
    already holds a cfg passes it, and nothing is re-read.
    """
    if cfg is None:
        cfg = _default_cfg()
    try:
        return session_events.resolve_session_root(cfg)
    except session_events.SessionStreamNotConfigured as exc:
        raise SessionLedgerError(
            f"{exc}；CLI 侧四个入口：$SESS_EVENTS_STATE_DIR、$LWA_STATE_DIR、"
            f"配置 engine.session_state_dir、配置 paths.state_dir") from None


def _default_cfg() -> dict:
    from . import agent_config
    from . import config as config_mod
    return config_mod.load(overrides=agent_config.overrides())


def sessions_path(cfg: dict | None = None) -> Path:
    return session_events.resolve_sessions_path(cfg if cfg is not None else _default_cfg())


def issue_sessions_path(cfg: dict | None = None) -> Path:
    """``issue_sessions.json`` beside ``sessions.json`` (engine reads it there)."""
    return sessions_path(cfg).parent / ISSUE_SESSIONS_NAME


def ledger_path(cfg: dict | None = None) -> Path:
    return root(cfg) / LEDGER_NAME


def events_path(cfg: dict | None = None) -> Path:
    return root(cfg) / EVENTS_NAME


# ------------------------------------------------------------------- reads
def _read_map(path: Path) -> dict:
    """Read via the broker's shared-open reader so a reader never blocks a write.

    A plain ``open`` on Windows asks for no delete sharing, which makes
    ``os.replace`` fail with ``WinError 5`` for as long as the handle is held
    (#129 P0-1). Every reader of these maps goes through this one helper.
    """
    from . import session_map_store

    try:
        data = json.loads(session_map_store.read_text_shared(path))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_issue_sessions(cfg: dict | None = None) -> dict:
    return _read_map(issue_sessions_path(cfg))


def load_sessions(cfg: dict | None = None) -> dict:
    return _read_map(sessions_path(cfg))


def register_session_key(name: str, sid: str, cfg: dict | None = None) -> str:
    """Record ``name -> sid`` in ``sessions.json``; returns a one-line report.

    Equivalent to the workbench's ``sessions.py set`` without the CLI: the
    event has already been emitted by ``bind``. Idempotent, and a failure is
    reported instead of raised -- the registration is not a precondition of
    the binding itself.

    The write itself belongs to :mod:`super_agent.session_broker` (#129): this
    module no longer rewrites the whole map, so two CLIs binding different keys
    cannot drop each other's row.
    """
    from . import session_broker

    return session_broker.register_key(name, sid, cfg=cfg)


def bind_session(thread: str, role: str, sid: str, name: str = "",
                 extra: dict | None = None, cfg: dict | None = None) -> dict:
    """Record ``issue_sessions[thread][role]`` (and the key, when named).

    Forwarder: the write belongs to :mod:`super_agent.session_broker`, so
    ``bind`` and ``start`` cannot race the engine's reader (#129).
    """
    from . import session_broker

    return session_broker.bind_role(thread, role, sid, name=name, extra=extra, cfg=cfg)


def close_session(thread: str, cfg: dict | None = None) -> dict:
    """Drop ``issue_sessions[thread]`` once every bound session is archived."""
    from . import session_broker

    return session_broker.close_thread(thread, cfg=cfg)


def unbind_session(thread: str, roles, cfg: dict | None = None) -> dict:
    """Drop the named role bindings of one thread, keeping the others (#196).

    Forwarder, for the same reason as :func:`close_session`: the write belongs
    to :mod:`super_agent.session_broker`, so it cannot race the engine's
    reader. The PM entry is filtered out there, not here.
    """
    from . import session_broker

    return session_broker.unbind_role(thread, roles, cfg=cfg)


def fixed_session_ids(is_fixed, cfg: dict | None = None) -> dict:
    """``{sid: name}`` for registered long-lived sessions.

    ``is_fixed`` is the predicate from ``role_config``: closing an issue must
    archive one-shot workers only. Archiving a registered assistant took the
    whole team offline once (#9), and archive is not reversible.
    """
    out: dict[str, str] = {}
    for name, item in load_sessions(cfg).items():
        if not is_fixed(name):
            continue
        sid = (item or {}).get("id") if isinstance(item, dict) else None
        if sid:
            out[str(sid)] = str(name)
    return out


# ------------------------------------------------------------------ writes
def ledger(row: dict, cfg: dict | None = None) -> None:
    """Append one ledger row (``t/role/act/repo/issue/ok/note``).

    The file is split by month, never rotated and never trimmed (#160): it is
    the raw material of the statistics a rotation would delete. The split lives
    in :mod:`super_agent.ledger_split`, because the ctx gate writes the same
    file and one of the two copies rotating while the other appended would put
    rows in a segment nothing reads.

    A split that carried unreadable lines says so on stderr. So does a split
    that had to terminate an unterminated last line (#172): both mean the file
    was not written by this module alone, which is the interesting part. The
    caller's own ``except`` still decides what a **failed** write means; this
    function only refuses to lose the fact silently.
    """
    line = {"t": dt.datetime.now().isoformat(timespec="seconds")}
    line.update(row)
    path = ledger_path(cfg)
    split = log_rotate.limits(cfg)["ledger_split"]
    try:
        result = ledger_split.append(path.parent, line, split=split)
    except (OSError, ledger_split.LedgerSplitError) as exc:
        # Named, not bare (#160 QA 新-c, the sibling of the ``emit`` path):
        # ``issue_cli._ledger`` only catches this type, so a ``PermissionError``
        # escaping here becomes a traceback after the comment was posted.
        # ``LedgerSplitError`` is the lock's refusal (#172) -- the same "this row
        # did not land", so it gets the same treatment.
        raise SessionLedgerError(
            f"台账写入失败：{path}（{type(exc).__name__}: {exc}）；本次行未写入"
        ) from None
    if result["bad"]:
        print(f"[警告] 台账切分跳过 {result['bad']} 行无法解析的内容"
              f"（旧段 {result['archived_to']}）", file=sys.stderr)
    if result["newline_added"]:
        print(f"[警告] 旧段 {result['archived_to']} 末行缺换行，切分前已补齐，"
              f"未与后续行拼行", file=sys.stderr)


class _FileLock:
    """Cross-process lock around "read last seq, append one line"."""

    def __init__(self, path: Path, timeout: float = LOCK_TIMEOUT_S):
        self.path = Path(path)
        self.timeout = timeout
        self._fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        if os.path.getsize(self.path) == 0:
            fh.write(b"0")
            fh.flush()
        deadline = time.time() + self.timeout
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= deadline:
                    fh.close()
                    raise SessionLedgerError(
                        f"events lock busy > {self.timeout}s: {self.path}") from None
                time.sleep(0.01)
        self._fh = fh
        return self

    def __exit__(self, *_exc):
        fh, self._fh = self._fh, None
        if fh is None:
            return False
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()
        return False


def _last_seq(path: Path) -> int:
    seq = 0
    for seg in (path.with_name(path.name + ".1"),
                path.with_name(path.name + ".2"), path):
        if not seg.is_file():
            continue
        try:
            with open(seg, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    try:
                        seq = max(seq, int(rec.get("seq") or 0))
                    except (TypeError, ValueError):
                        continue
        except OSError:
            continue
    return seq


def emit(event_type: str, *, cfg: dict | None = None, **fields) -> dict:
    """Append one lifecycle event; ``seq`` is assigned under the file lock.

    Only scalar payload keys are accepted, and only the whitelist above: a
    body or a token in the stream is a leak that no later cleanup can undo.
    """
    payload = {}
    for key, value in fields.items():
        if key not in PAYLOAD_KEYS or key in ("seq", "at", "type"):
            raise SessionLedgerError(f"emit: 字段 {key!r} 不在白名单内")
        if isinstance(value, (dict, list, tuple, set)):
            raise SessionLedgerError(f"emit: 字段 {key} 只接受标量")
        if value is not None:
            payload[key] = value
    path = events_path(cfg)
    limit = log_rotate.event_line_limit(cfg, override=MAX_EVENT_LINES)
    try:
        with _FileLock(path.with_name(LOCK_NAME)):
            # UTC, not the machine's zone (#144): a bare ``dt.datetime.now()
            # .astimezone()`` stamps the host offset, and this stream is read
            # positionally as a time order, so a mixed-offset row lands in the
            # wrong place. See ``sess_events.validate`` for the same fix.
            record = {"seq": _last_seq(path) + 1,
                      "at": dt.datetime.now(dt.timezone.utc).isoformat(
                          timespec="seconds"),
                      "type": str(event_type)}
            record.update(payload)
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path, limit)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(record, ensure_ascii=False,
                                    sort_keys=True) + "\n")
    except OSError as exc:
        # Named, not bare (#160 QA 新-c): ``issue_cli`` and ``at_cli`` catch
        # :class:`SessionLedgerError`, so a ``PermissionError`` escaping here
        # becomes a traceback **after** the comment was already posted.
        raise SessionLedgerError(
            f"事件写入失败：{path}（{type(exc).__name__}: {exc}）；本次事件未写入"
        ) from None
    return record


def _rotate_if_needed(path: Path, limit: int = MAX_EVENT_LINES) -> None:
    """Rotate when the segment holds ``limit`` **data** rows (#160 QA 新-2).

    The count comes from ``log_rotate.data_rows``, the same function
    ``store._append_bounded`` uses. Counting physical lines read one more than
    the bound after every rotation — the fresh segment starts with a marker row —
    so a configured 10 stored 9 and the two writers disagreed about one number.

    ``OSError`` is wrapped (#160 QA 新-c): an unreadable segment used to surface
    as a bare ``PermissionError``, and ``issue_cli`` only catches
    :class:`SessionLedgerError` — so the traceback arrived *after* the comment had
    been posted. A count that cannot be read is a refused write, named as one.
    """
    try:
        count = log_rotate.data_rows(path)
        if count < limit:
            return
        log_rotate.rotate(path)
    except OSError as exc:
        raise SessionLedgerError(
            f"事件流轮转失败：{path} 计数 {limit} 行上限时出错"
            f"（{type(exc).__name__}: {exc}）；本次事件未写入") from None
