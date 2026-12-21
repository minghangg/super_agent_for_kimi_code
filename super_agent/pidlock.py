"""Single-instance guard: ``state/engine.pid`` created with O_CREAT|O_EXCL.

The file is created atomically, so two processes racing for the same state
directory cannot both win: one creates it, the other gets ``FileExistsError``
and reads the incumbent. Content is ``{pid, started_at, cmdline_hash}``.

A file is *stale* only when the recorded pid is not alive, or when it is alive
but its command line no longer matches the recorded hash (the pid was reused by
an unrelated process). Stale files are taken over by unlink + exclusive
re-create, which keeps the same race semantics. Normal exit removes the file;
an abnormal exit leaves it and the stale detection cleans it up next start.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path


class LockError(RuntimeError):
    pass


def _cmdline_hash(argv: list[str] | None = None) -> str:
    parts = list(argv if argv is not None else ["engine"])
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:16]


from . import platform_parts
from .platform_parts import procs as _procs


def process_alive(pid: int) -> bool:
    """Best-effort liveness probe that does not signal the process.

    Forwarder to :func:`super_agent.platform_parts.process_alive` (#201 batch 1):
    the five per-module copies this used to be one of disagreed about what a
    failed probe means, and the POSIX branch has to be right in one place.

    Callers that must not read "no probe could tell" as "gone" use
    :func:`process_state` instead; :meth:`PidLock.is_stale` does.
    """
    return _procs.process_alive(pid)


def process_state(pid: int) -> bool | None:
    """``True`` alive / ``False`` gone / ``None`` no probe could tell."""
    return _procs.process_state(pid)


def _wmic_cmdline(pid: int) -> str | None:
    """``wmic`` probe. Absent on recent Windows builds, so this may return None.

    A forwarder, kept as a module-level name on purpose:
    ``tests/test_m0_runtime.py:875`` assigns ``pidlock._wmic_cmdline`` directly,
    and :func:`_probe_cmdline` resolves it through the module globals on every
    call, so that patch still lands.
    """
    return _procs.wmic_cmdline(pid)


def _cim_cmdline(pid: int) -> str | None:
    """``Get-CimInstance`` fallback: the probe that still works without wmic."""
    return _procs.cim_cmdline(pid)


#: A pid's command line cannot change while the process lives, and a reused pid
#: inside seconds is not a case this check has to answer. The probe is expensive
#: on a machine without ``wmic`` (one PowerShell start per call, measured ~1s),
#: and a single lock decision asks it several times - three of those calls are
#: the same question. The TTL keeps the answer fresh without paying again.
_CMDLINE_TTL_S = 3.0
_CMDLINE_CACHE: dict[int, tuple[float, "str | None"]] = {}
_CMDLINE_CACHE_MAX = 256


def _pid_cmdline(pid: int) -> str | None:
    """Command line of ``pid`` when the platform can report it, else None.

    Windows tries ``wmic`` first and the CIM/PowerShell probe second: wmic is
    gone from recent builds, and without a fallback every pid-reuse check would
    silently pass and only a human could ever clear a stale lock. None is
    returned only after *both* probes failed, which keeps the caller's
    conservative "assume it is the incumbent" behaviour instead of guessing.

    Answers are cached for :data:`_CMDLINE_TTL_S` seconds (see above); ``None``
    is cached too, so a machine where neither probe works stops paying for the
    same failure several times in one decision.
    """
    key = int(pid)
    now = time.monotonic()
    hit = _CMDLINE_CACHE.get(key)
    if hit is not None and now - hit[0] < _CMDLINE_TTL_S:
        return hit[1]
    text = _probe_cmdline(key)
    if len(_CMDLINE_CACHE) >= _CMDLINE_CACHE_MAX:
        _CMDLINE_CACHE.clear()
    _CMDLINE_CACHE[key] = (now, text)
    return text


def _probe_cmdline(pid: int) -> str | None:
    """The uncached question: ``wmic``, then PowerShell, then ``/proc``.

    The *order* stays here, not in ``platform_parts``: whether a missing answer
    clears a stale lock is ``pidlock``'s decision, so a reviewer reads it next to
    that decision. ``os.name`` now comes from the one platform module.
    """
    if platform_parts.is_windows():
        text = _wmic_cmdline(pid)
        if text is None:
            text = _cim_cmdline(pid)
        return text
    return _procs.proc_cmdline(pid)


def _cmdline_matches(pid: int, recorded_hash: str, *, unknown: bool = True) -> bool:
    """Compare a live command line, with the caller choosing the unknown answer.

    Lock takeover keeps the historical ``unknown=True`` incumbent answer. A
    destructive signal uses ``unknown=False`` instead: no command line means no
    proof of identity, so it must not be sent.
    """
    text = _pid_cmdline(pid)
    if text is None:
        return unknown
    return _cmdline_hash(text.split()) == recorded_hash or \
        _cmdline_hash([text]) == recorded_hash


def matches_record(pid: int, recorded_hash: str) -> bool:
    """Does the live ``pid`` still run the command line the record names?

    Public name for the pid-reuse check used before a signal. The lock-takeover
    path keeps the old conservative-incumbent answer; this path refuses when
    the command line cannot be read, because an unknown identity is not proof.
    """
    return _cmdline_matches(pid, recorded_hash, unknown=False)


def matches_record_or_none(pid: int, recorded_hash: str):
    """The tri-state identity check: ``True``/``False``/``None``.

    ``None`` means the command line could not be read - "I could not verify"
    instead of matches_record's "I verified and it is not the one". Callers
    that act on the difference (renew a lease, refuse a signal) need the two
    answers apart: a transient probe failure must not read as a reused pid.
    """
    return _cmdline_matches(pid, recorded_hash, unknown=None)


class PidLock:
    def __init__(self, path: str | Path, *, argv: list[str] | None = None):
        self.path = Path(path)
        self.argv = list(argv) if argv is not None else ["engine"]
        # Record the *actual* command line when the platform can report it.
        # Hashing the caller's abstract argv instead would never match the real
        # process, and every live holder would look stale.
        self.hash = self._identity()
        self.info: dict = {}
        self.acquired = False
        self.took_over = False
        # Why the last ``try_acquire`` refused, when the reason is not simply
        # "someone else holds a live lock" (a stale lock nobody can delete).
        self.refusal = ""

    def _identity(self) -> str:
        text = _pid_cmdline(os.getpid())
        if text:
            return _cmdline_hash(text.split())
        return _cmdline_hash(self.argv)

    # ------------------------------------------------------------------ state
    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _create(self) -> dict:
        payload = {"pid": os.getpid(), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "cmdline_hash": self.hash, "argv": self.argv}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return payload

    def is_stale(self, info: dict | None = None) -> bool:
        """True when the record's holder is provably gone or provably reused.

        ``process_state`` - not ``process_alive`` - because the two "no" answers
        are not the same question. ``False`` means the pid is gone and taking
        over is right. ``None`` means no probe could tell; taking over then
        would hand the single-instance guarantee to a second engine whenever a
        probe merely broke, so an untellable pid is treated as the incumbent
        (the same direction ``_cmdline_matches`` already takes when the command
        line cannot be read).
        """
        info = self.read() if info is None else info
        if not info:
            return True
        pid = info.get("pid")
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return True
        state = process_state(pid)
        if state is False:
            return True
        if state is None:
            return False
        return not _cmdline_matches(pid, str(info.get("cmdline_hash") or ""))

    def try_acquire(self) -> tuple[bool, dict]:
        """``(acquired, info)``. On refusal ``info`` is the incumbent's record."""
        self.refusal = ""
        try:
            self.info = self._create()
            self.acquired = True
            return True, dict(self.info)
        except FileExistsError:
            pass
        info = self.read()
        if not info:
            # A concurrent creator holds the file but has not written it yet:
            # ``O_EXCL`` makes the creation atomic, the content is written right
            # after. Re-reading briefly stops a mid-create file from looking
            # stale, which would let two processes both "take it over".
            for _ in range(20):
                time.sleep(0.01)
                info = self.read()
                if info:
                    break
        if self.is_stale(info):
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                # A stale lock that cannot be unlinked is a refusal, not a crash:
                # starting without the lock would break the single-instance
                # guarantee, so the caller reports it and exits with the lock
                # error code.
                #
                # The cause differs by platform -- Windows refuses to unlink a
                # file some handle still holds (``[WinError 32]``); POSIX unlinks
                # held files happily and refuses only when the directory itself
                # does (read-only mount, another owner's state dir). The message
                # names both because the *outcome* is identical on both and the
                # caller must not see a Windows-only story on Linux (#203).
                self.refusal = (f"stale lock {self.path.name} cannot be removed "
                                f"({type(exc).__name__}: {exc}); it is held open or "
                                f"its directory is not writable -- clear it, then retry")
                return False, info
            try:
                self.info = self._create()
                self.acquired = True
                self.took_over = True
                return True, dict(self.info)
            except FileExistsError:
                return False, self.read()
        return False, info

    def release(self) -> None:
        if not self.acquired:
            return
        info = self.read()
        if int(info.get("pid") or -1) == os.getpid():
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                # A handle held open by somebody else can keep our own lock on
                # disk on Windows. Releasing must never raise from a ``finally``:
                # the next start sees a stale lock and reports it by name.
                self.refusal = (f"lock {self.path.name} could not be removed "
                                f"({type(exc).__name__}: {exc})")
        self.acquired = False

    def describe(self, info: dict | None = None) -> str:
        if self.refusal:
            return self.refusal
        info = self.read() if info is None else info
        if not info:
            return "engine.pid absent or empty"
        return (f"engine.pid held by pid={info.get('pid')} "
                f"since={info.get('started_at')} hash={info.get('cmdline_hash')}")

    def __enter__(self) -> "PidLock":
        ok, info = self.try_acquire()
        if not ok:
            raise LockError(f"another engine owns this state dir: {self.describe(info)}")
        return self

    def __exit__(self, *_exc) -> None:
        self.release()
