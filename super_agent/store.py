"""Local store: compact index, append-only event log, cursor, counters.

Two properties are load-bearing for M0 and each is testable on its own:

* ``index.json`` is replaced atomically. A crash after the temporary file is
  written but before the rename leaves the previous index intact.
* ``events.jsonl`` and ``outbox.jsonl`` are bounded; when the current segment
  reaches its line limit it rotates to ``.1`` (and ``.1`` to ``.2``), so disk
  usage does not grow without limit.
* ``cursor.json`` records per-issue comment cursors so a second run does not
  re-read comments the first run already saw.

The outbox state machine lives in :mod:`super_agent.store_outbox`. ``Store``
composes one :class:`~super_agent.store_outbox.StoreOutbox` and forwards the
old public methods, so the strict reads, the transitions, the recovery path
and the rotation bound stay in one place.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from . import index_guard, log_rotate, store_cursor, store_index_recovery, store_outbox

# Re-exported for the callers that still import these from ``store``: the
# state machine moved, its public names did not.
from .store_outbox import (  # noqa: F401
    NON_IDEMPOTENT,
    OUTBOX_DONE,
    OUTBOX_IN_FLIGHT,
    OUTBOX_PREPARED,
    OUTBOX_RECONCILE,
    OUTBOX_UNCERTAIN,
    OUTBOX_WAITING,
    UNFINISHED,
    action_id,
)

# Test seam: called with the temporary path right before the atomic rename.
# A test can set this to a callable that raises, proving the old file survives.
FAULT_HOOK = None

#: Monotonic part of the temporary file's operation id (see
#: :func:`_operation_id`). Module-level so two writes in one process differ.
_OPERATION_SEQ = 0


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``path`` through a uniquely named temporary file, then rename.

    The temporary name carries a **unique operation id** (pid + a monotonic
    counter + a random tail), not just ``<name>.tmp``. Two writers sharing one
    temporary file is a defect of its own: writer B's ``open(..., "w")``
    truncates writer A's half-written JSON, and then one of the two renames a
    file that holds the other's bytes. P4-2 removes the concurrency at the lock,
    and this makes the remaining window impossible to corrupt.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{_operation_id()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        hook = FAULT_HOOK
        if hook is not None:
            hook(tmp)
        os.replace(tmp, path)
    finally:
        # After a successful rename the temporary file is already gone, so this
        # is a no-op there; after a failed write it removes the residue.
        tmp.unlink(missing_ok=True)


def _operation_id() -> str:
    """``<pid>-<counter>-<random>``: unique across writers and across calls.

    The pid separates processes, the counter separates two writes in one
    process, and the random tail covers a pid reused after a restart.
    """
    global _OPERATION_SEQ
    _OPERATION_SEQ += 1
    return f"{os.getpid()}-{_OPERATION_SEQ}-{secrets.token_hex(4)}"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(
        timespec="seconds")


# The runtime root moved from ``state/`` to ``data/``. A migration that stops
# half way must not be read as a clean start: an empty index silently resets
# ``action_attempted()`` to 0, which is exactly the at-most-once guard.
MIGRATION_MARKER = ".migrating"

# Non-JSONL state files whose loader swallows a parse error and returns empty
# defaults. Each one is checked before the first write: a half-written file is
# refused instead of being read as an empty state.
STRICT_JSON = ("index.json", "outbox_state.json", "cursor.json", "health.json",
               "counters.json", "run_heartbeat.json")

# Anything here means "this root has been written by the engine". The fallback
# from ``data/`` to ``state/`` keys off presence, never off a file count: the
# engine writes only what a round needs, so a complete run leaves 5 of 9.
ENGINE_FILES = ("index.json", "events.jsonl", "outbox.jsonl", "outbox_state.json",
                "cursor.json", "counters.json", "run_heartbeat.json",
                "health.json", "engine.pid")


class CursorRefused(RuntimeError):
    """The cursor cannot be trusted, so the round must not start.

    A separate class from ``RuntimeError`` on purpose: ``cli`` turns it into a
    refusal with the rebuild command, and the recovery path treats it as a
    startup refusal rather than an error inside a round.
    """


class IndexRefused(RuntimeError):
    """index.json cannot be read, so no write-back may happen this process.

    Raised by :meth:`Store.save_index` on every write path - the round's two
    saves, ``replay``, ``unblock``, ``resolve`` and the exit flush - so a
    single gate covers all of them. Writing an empty index over the file that
    could not be read loses ``assignments`` and ``release_frames``, neither of
    which the event log can rebuild.
    """


def check_migration(root: Path, *, accept_empty_index: bool = False) -> None:
    """Refuse to start on a half-finished migration.

    Two criteria, neither of which counts files:

    * the ``.migrating`` marker exists (the migration was interrupted);
    * one of :data:`STRICT_JSON` exists but does not parse (the copy was cut).

    ``events.jsonl``/``outbox.jsonl`` are deliberately absent: they are
    append-only JSONL, a torn last line is tolerated by the readers, and
    refusing them would reject a normal round.

    ``accept_empty_index`` exempts ``index.json`` alone, and only for the
    explicit ``--accept-empty-index``: a corrupt index refuses the start, so the
    flag that says "rebuild from empty" could never be reached on the restart
    that needs it. Every other strict file is checked either way.
    """
    marker = root / MIGRATION_MARKER
    if marker.is_file():
        raise RuntimeError(
            f"迁移未完成：{marker} 存在。先跑 tools/migrate_state_to_data.py，"
            "或确认无需迁移后手工删除该标记。")
    for name in STRICT_JSON:
        if accept_empty_index and name == "index.json":
            continue
        path = root / name
        if not path.is_file():
            continue
        _data, kind, error = index_guard.read(path)
        if kind == index_guard.MISSING:
            continue
        if kind == index_guard.TRANSIENT:
            # A lock is a wait, not a loss: the same distinction
            # ``index_guard`` draws for a running process has to hold at
            # startup, or a momentary ``PermissionError`` reads as a corrupt
            # copy and the message sends a person to restore a file that is
            # intact.
            raise RuntimeError(
                f"运行态文件暂时读不到：{path}（{error}）。拒绝启动；"
                "原文件未改动，等占用解除后重试。")
        if kind:
            raise RuntimeError(
                f"运行态文件损坏：{path} 不是合法 JSON（{error}；疑似迁移搬到一半"
                "被中断）。拒绝启动；请从快照恢复或重跑迁移脚本。")


def choose_root(data: str | Path, legacy: str | Path | None = None) -> tuple[Path, str]:
    """Pick the runtime root and describe the choice.

    ``data/`` wins whenever it holds any engine file; ``legacy`` is read only
    when handed in, and reported when both hold state. No default for
    ``legacy`` (#140): it was the literal ``"state"``, found by name.
    """
    data = Path(data)
    data_has = any((data / name).is_file() for name in ENGINE_FILES)
    legacy = Path(legacy) if legacy is not None else None
    legacy_has = legacy is not None and any(
        (legacy / name).is_file() for name in ENGINE_FILES)
    if not data_has and legacy_has:
        return legacy, f"runtime state read from legacy path {legacy}"
    if data_has and legacy_has:
        return data, (f"both {data} and {legacy} contain engine state; using "
                      f"{data} (delete {legacy} after you confirm the migration)")
    return data, ""


class Store:
    def __init__(self, root: str | Path, *, max_event_lines: int = 10_000,
                 max_outbox_lines: int = 5_000, outbox_stale_s: float = 300,
                 accept_empty_index: bool = False):
        self.root = Path(root)
        self.max_event_lines = max_event_lines
        self.index_path = self.root / "index.json"
        self.events_path = self.root / "events.jsonl"
        self.outbox_path = self.root / "outbox.jsonl"
        self.outbox_state_path = self.root / "outbox_state.json"
        self.cursor_path = self.root / "cursor.json"
        self.counters_path = self.root / "counters.json"
        self.heartbeat_path = self.root / "run_heartbeat.json"
        self.health_path = self.root / "health.json"
        self.pid_path = self.root / "engine.pid"
        check_migration(self.root, accept_empty_index=accept_empty_index)
        self.root.mkdir(parents=True, exist_ok=True)
        # The outbox state machine owns its paths, its history bound, its
        # stale threshold and the external-action counter it reports; the two
        # properties below forward mutations so an existing caller can still
        # retune them on the store.
        self._outbox = store_outbox.StoreOutbox(
            state_path=self.outbox_state_path, history_path=self.outbox_path,
            counters_path=self.counters_path,
            max_history_lines=max_outbox_lines, stale_s=outbox_stale_s,
            # Resolved through this module's global on every call, so a test
            # that patches ``store.atomic_write_text`` still intercepts the
            # outbox writes.
            write_text=lambda path, text: atomic_write_text(path, text))
        # Set by ``load_index`` when the file exists but cannot be trusted. Every
        # write-back path checks it through ``save_index``, so the unreadable
        # file is never replaced by the empty skeleton the reader fell back to.
        self._index_error = ""
        self._index_quarantined = ""
        # Latched once this process hands the round the empty skeleton (#213).
        # A later successful read does not clear it: the skeleton in memory is
        # older than that file, so saving it would overwrite a restored index.
        self._index_skeleton_served = False
        # ``--accept-empty-index``: a person declared the loss acceptable, so the
        # gate below reopens. Never a default (see ``cli._index_options``).
        self._accept_empty = bool(accept_empty_index)

    # ------------------------------------------------- outbox configuration
    @property
    def max_outbox_lines(self) -> int:
        return self._outbox.max_history_lines

    @max_outbox_lines.setter
    def max_outbox_lines(self, value: int) -> None:
        self._outbox.max_history_lines = int(value)

    @property
    def outbox_stale_s(self) -> float:
        return self._outbox.stale_s

    @outbox_stale_s.setter
    def outbox_stale_s(self, value: float) -> None:
        self._outbox.stale_s = float(value)

    @property
    def outbox(self) -> store_outbox.StoreOutbox:
        """The composed outbox object for callers moving off the forwarders."""
        return self._outbox

    # ------------------------------------------------------------------ index
    def accept_empty_index(self) -> None:
        """Allow the write-back even though ``index.json`` cannot be read.

        Only ``--accept-empty-index`` calls this. It does not hide the fault:
        the unreadable file is still moved aside, and the round still logs
        ``index.accepted_empty``. It only reopens ``save_index``, because a
        person declared the loss acceptable and the rebuild has to start
        somewhere. See ``cli._index_options`` for what is lost.
        """
        self._accept_empty = True

    def load_index(self) -> dict:
        """The index, or the empty skeleton when it cannot be read.

        Tolerant on purpose, like ``load_cursor``: ``status``, ``doctor`` and
        ``brief`` must be able to *report* a fault instead of dying on it. What
        changes is that "could not read" is no longer indistinguishable from
        "empty" - the instance remembers it in ``_index_error`` and
        :meth:`save_index` refuses every write-back while it is set.

        Two faults, two treatments (#213). A **transient** refusal (the file is
        locked, ``PermissionError``) is retried and then left in place: its
        bytes are the only copy. A **corrupt** file is the only one moved aside,
        which is #78's behaviour unchanged.

        The skeleton is latched once served (``_index_skeleton_served``) and a
        later successful read does **not** clear it. A process that handed the
        round an empty index must never write that index back: the file may have
        been restored by hand while the round was running, and the skeleton in
        memory predates it. This is the whole of #213's second defect - the
        engine reloaded, saw a good file, cleared the fault, and saved the stale
        skeleton over 338 assignments.
        """
        data, kind, error = index_guard.read(self.index_path)
        if kind == index_guard.MISSING:
            if not self._index_error:
                self._index_error = self._kept_copy_problem()
            # Only a genuinely first start may still be written back: no file
            # and no kept copy means there is nothing older to overwrite.
            if self._index_error:
                self._index_skeleton_served = True
            return index_guard.skeleton()
        if kind == index_guard.TRANSIENT:
            self._index_error = error
            self._index_skeleton_served = True
            return index_guard.skeleton()
        if kind == index_guard.CORRUPT:
            self._index_error = error
            self._quarantine_index(self._index_error)
            self._index_skeleton_served = True
            return index_guard.skeleton()
        if not isinstance(data, dict):
            self._index_error = (f"top-level is {type(data).__name__}, "
                                 "not an object")
            self._quarantine_index(self._index_error)
            self._index_skeleton_served = True
            return index_guard.skeleton()
        if not self._index_skeleton_served:
            self._index_error = ""
        data.setdefault("version", 1)
        data.setdefault("meta", {})
        data.setdefault("issues", {})
        data.setdefault("assignments", {})
        return data

    def save_index(self, data: dict) -> None:
        """Write the index back, unless it could not be read this process.

        The gate is here, not in each caller: six paths write this file, and
        one missed path would overwrite the unreadable file with the empty
        value the reader fell back to.
        """
        if self._index_error and self._accept_empty:
            # The loss was declared acceptable: record it, then let this one
            # write through. What lands is a fresh skeleton, not the old bytes.
            self._accept_empty = False
            self.log_event({"type": "index.accepted_empty", "at": _iso(time.time()),
                            "error": self._index_error,
                            "quarantined": self._index_quarantined})
            self._index_error = ""
            self._index_skeleton_served = False
        if self._index_error:
            raise IndexRefused(
                f"refusing to write {self.index_path}: it was unreadable this "
                f"process ({self._index_error}); kept copy: "
                f"{self._index_quarantined or 'none'}")
        if self._index_skeleton_served:
            raise IndexRefused(
                f"refusing to write {self.index_path}: this process already "
                "handed out the empty skeleton, so what it holds predates the "
                "file. Reload the index (a new round or process) before writing; "
                "if the loss is acceptable, rerun with --accept-empty-index")
        atomic_write_text(self.index_path,
                          json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    def reload_verified(self) -> dict:
        """Re-read ``index.json`` strictly and reopen write-back if it verifies.

        A thin forwarder: the strict read, the refusals and the event ordering
        live in :func:`super_agent.store_index_recovery.reload_verified`. That
        path clears the #213 latches only after the success event lands, and
        never treats a vanished file as a fresh root once a fault was named.
        """
        return store_index_recovery.reload_verified(
            self, refused_cls=IndexRefused)

    @property
    def index_quarantined(self) -> str:
        """Name of the file the unreadable index was moved to, or ``""``."""
        return self._index_quarantined

    @property
    def index_unreadable(self) -> str:
        """Why this process must not write ``index.json`` back, or ``""``.

        Unlike :meth:`index_problem` this reads the stored marker: after a
        quarantine the path is empty, so a fresh probe says "fresh root".
        """
        return self._index_error

    @property
    def index_writable(self) -> bool:
        """True when a write-back may happen now (live flag, not a cached one).

        A latched skeleton (#213) keeps it false even after a good read: the
        value in memory is older than the file it would replace.
        """
        return (not self._index_error and not self._index_skeleton_served) \
            or self._accept_empty

    def locked_write(self, mutate):
        """Read, mutate, write and read back while holding ``engine.pid`` (P4-2).

        Every writer outside the round goes through this: the lock is taken
        **before** the read, so no second writer can land between the read and
        the write, and the read-back proves the bytes on disk are the ones this
        operation intended. A failure inside the lock writes nothing.

        ``mutate`` receives the index and returns whatever the caller needs to
        report; it must not touch the disk itself. The lock is released in a
        ``finally``, so a raising mutation leaves the file as it found it.

        The engine's own round does not use this: it already runs under
        ``engine.pid`` for the whole round (``cli.cmd_once``/``cmd_run``), and
        taking it again would deadlock against itself.
        """
        from .pidlock import LockError, PidLock

        lock = PidLock(self.pid_path, argv=["super_agent", "index-write"])
        try:
            acquired, info = lock.try_acquire()
        except (LockError, OSError) as exc:
            raise IndexRefused(
                f"engine.pid 不可用（{type(exc).__name__}: {exc}）；"
                f"没有写 {self.index_path}") from None
        if not acquired:
            raise IndexRefused(
                f"引擎持有 engine.pid（pid={info.get('pid')}）；先停引擎再写 "
                f"{self.index_path} —— 第二个写者会丢掉一轮的行")
        try:
            index = self.load_index()
            if not self.index_writable:
                raise IndexRefused(
                    f"refusing to write {self.index_path}: it was unreadable this "
                    f"process ({self._index_error or 'skeleton already served'})")
            result = mutate(index)
            self.save_index(index)
            back = self.load_index()
            return result, back
        finally:
            lock.release()

    def _kept_copy_problem(self) -> str:
        """Why a missing ``index.json`` is still a fault, or ``""``."""
        return index_guard.kept_copy_problem(self.index_path)

    def index_problem(self) -> str:
        """Why ``index.json`` cannot be trusted right now, or ``""`` when it can.

        Pure read: parses once, never writes, never quarantines. Mirrors
        ``cursor_problem`` so the two faults are reported the same way.
        """
        return index_guard.problem(self.index_path)

    def _quarantine_index(self, why: str) -> str:
        """Move the unreadable ``index.json`` aside; return the kept name.

        Not the ``decide_watch`` behaviour: that file is advisory, this one
        holds the assignments and the release ledger. A rename that fails is
        therefore a hard refusal - the error grows and every write stays
        refused - never "continue with an empty state".

        Once per process, so one fault leaves one ``.corrupt.*`` file.
        """
        if self._index_quarantined:
            return self._index_quarantined
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = self.index_path.with_name(f"{self.index_path.name}.corrupt.{stamp}")
        try:
            os.replace(self.index_path, target)
        except OSError as exc:
            self._index_error = f"{why}; quarantine failed: {exc}"
            return ""
        self._index_quarantined = target.name
        return target.name

    # ----------------------------------------------------------------- events
    def log_event(self, event: dict) -> None:
        log_rotate.append_bounded(self.events_path, event,
                                  self.max_event_lines)

    def log_outbox(self, record: dict) -> None:
        """Bounded transition history (forwarder to ``StoreOutbox.history``).

        Kept as the one-shot shortcut used by
        :func:`engine_parts.dispatch_gate.dispatch`: a record passed here is
        already a finished observation and only goes to the rotating history.
        Stateful actions go through :meth:`begin_action` and its transitions,
        whose unfinished records live in ``outbox_state.json`` and therefore
        survive rotation.
        """
        self._outbox.history(record)

    # ------------------------------------------------------- outbox state machine
    # Thin forwarders: the state machine, its strict reads and its recovery
    # path live in :class:`super_agent.store_outbox.StoreOutbox`. Callers keep
    # using these names until they move to the object.
    def load_outbox_state(self) -> dict:
        """The outbox state, or ``outbox_guard.OutboxRefused``."""
        return self._outbox.load_state()

    def outbox_problem(self) -> str:
        """Why ``outbox_state.json`` cannot be used right now, or ``""``."""
        return self._outbox.problem()

    def save_outbox_state(self, data: dict) -> None:
        """Write the state atomically, unless the file cannot be trusted."""
        self._outbox.save_state(data)

    def begin_action(self, aid: str, *, verb: str, kind: str = "",
                     assignment_id: str | None = None,
                     input_ref: str = "", payload: dict | None = None,
                     issue: int | None = None,
                     reuse: bool = False) -> dict:
        """Forwarder: see :meth:`StoreOutbox.begin`."""
        return self._outbox.begin(
            aid, verb=verb, kind=kind, assignment_id=assignment_id,
            input_ref=input_ref, payload=payload, issue=issue, reuse=reuse)

    def mark_in_flight(self, aid: str) -> dict:
        return self._outbox.mark_in_flight(aid)

    def mark_done(self, aid: str, *, sid: str | None = None,
                  prompt_id: str | None = None, comment_id=None) -> dict:
        return self._outbox.mark_done(aid, sid=sid, prompt_id=prompt_id,
                                      comment_id=comment_id)

    def mark_uncertain(self, aid: str, reason: str = "") -> dict:
        return self._outbox.mark_uncertain(aid, reason=reason)

    def mark_reconciling(self, aid: str) -> dict:
        return self._outbox.mark_reconciling(aid)

    def mark_reconciled(self, aid: str, outcome: str,
                        detail: str = "") -> dict:
        return self._outbox.mark_reconciled(aid, outcome, detail)

    def outbox_action(self, aid: str) -> dict | None:
        return self._outbox.action(aid)

    def action_attempted(self, aid: str) -> int:
        """Forwarder: see :meth:`StoreOutbox.attempted`."""
        return self._outbox.attempted(aid)

    def prune_attempts(self, prefix: str) -> list[str]:
        """Forwarder: see :meth:`StoreOutbox.prune_attempts`."""
        return self._outbox.prune_attempts(prefix)

    def unfinished_outbox(self) -> dict:
        return self._outbox.unfinished()

    def recover_outbox(self) -> dict:
        """Forwarder: see :meth:`StoreOutbox.recover`."""
        return self._outbox.recover()

    def reconcile_queue(self) -> list[dict]:
        return self._outbox.reconcile_queue()

    def waiting_person(self) -> list[dict]:
        return self._outbox.waiting_person()

    def stuck_outbox(self, now: float | None = None) -> list[dict]:
        return self._outbox.stuck(now)

    # ----------------------------------------------------------------- cursor
    def cursor_problem(self) -> str:
        """Forwarder: see :func:`store_cursor.problem`."""
        return store_cursor.problem(self.cursor_path, self.load_index())

    def cursor_gaps(self, cursor_issues: dict | None = None) -> list[str]:
        """Forwarder: see :func:`store_cursor.gaps`."""
        if cursor_issues is None:
            cursor_issues, _error = store_cursor.read_issues(self.cursor_path)
        return store_cursor.gaps(cursor_issues, self.load_index())

    def load_cursor(self, *, strict: bool = False) -> dict:
        """The cursor, or :class:`CursorRefused` when it cannot be trusted."""
        if strict:
            problem = self.cursor_problem()
            if problem:
                raise CursorRefused(problem)
        return store_cursor.load(self.cursor_path)

    def save_cursor(self, data: dict) -> None:
        atomic_write_text(self.cursor_path,
                          json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    # --------------------------------------------------------------- counters
    # Thin forwarders: the counter file and its one atomic write live with the
    # outbox state machine, because the history rows report this total.
    def load_counters(self) -> dict:
        """Forwarder: see :meth:`StoreOutbox.load_counters`."""
        return self._outbox.load_counters()

    def save_counters(self, data: dict) -> None:
        """Forwarder: see :meth:`StoreOutbox.save_counters`."""
        self._outbox.save_counters(data)

    def bump_external_actions(self, n: int = 1) -> int:
        """Forwarder: see :meth:`StoreOutbox.bump_external_actions`."""
        return self._outbox.bump_external_actions(n)

    # -------------------------------------------------------------- heartbeat
    def save_heartbeat(self, record: dict) -> None:
        """One line, replaced atomically every round of ``run``.

        An external watchdog reads this file to tell a live loop from a dead
        one: ``ts`` moves every round, ``round`` grows, and
        ``external_actions`` is the same persisted counter ``status`` prints.
        """
        atomic_write_text(self.heartbeat_path,
                          json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def load_heartbeat(self) -> dict:
        try:
            data = json.loads(self.heartbeat_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
