"""Per-runtime-root maintenance lock and clean-target path locks (V4 §6.6).

``<state_root>/maintenance.lock`` blocks configuration writes while a migration
job owns the root; a separate lock for a clean target lives in its existing,
allowed parent directory as ``.safkc-target-<sha>.lock`` so two controllers
pointing at the same target see one lock. Records carry job id, owner identity
(pid + command line hash), purpose and time; stale records are only taken over
by the same process-identity rules as :mod:`pidlock`.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import listener_config, pidlock, workbench_runtime_paths as runtime_paths

LOCK_NAME = "maintenance.lock"
TARGET_PREFIX = ".safkc-target-"
_TLS = threading.local()


class LockBusy(RuntimeError):
    """A maintenance lock is held by an active (or unreadable) owner."""

    def __init__(self, message: str, info: dict | None = None) -> None:
        super().__init__(message)
        self.info = dict(info or {})


def _identity_hash() -> str:
    text = pidlock._pid_cmdline(os.getpid())
    if text:
        return pidlock._cmdline_hash(text.split())
    return pidlock._cmdline_hash(list(sys.argv) or ["super_agent"])


def lock_path(runtime_root) -> Path:
    return Path(runtime_root) / LOCK_NAME


def read_lock(path) -> tuple[dict, bool]:
    """``(record, exists)``; a corrupt record returns ``({}, True)``."""
    target = Path(path)
    if not target.exists():
        return {}, False
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, True
    return (data if isinstance(data, dict) else {}), True


def _state(info: dict, *, probe=None, cmdline=None) -> str:
    """``active`` / ``stale`` / ``unknown`` using the pidlock identity rules."""
    if not isinstance(info, dict) or not info:
        return "unknown"
    pid = info.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return "unknown"
    state = (probe or pidlock.process_state)(pid)
    if state is False:
        return "stale"
    if state is None:
        return "unknown"
    recorded = str(info.get("cmdline_hash") or "")
    if recorded:
        check = cmdline or pidlock.matches_record_or_none
        match = check(pid, recorded)
        if match is False:
            return "stale"
        if match is None:
            return "unknown"
    return "active"


def inspect_lock(path, *, probe=None, cmdline=None) -> dict:
    info, exists = read_lock(path)
    if not exists:
        return {"exists": False, "state": "free", "info": {}}
    state = _state(info, probe=probe, cmdline=cmdline)
    safe = {key: info.get(key) for key in
            ("job_id", "pid", "purpose", "acquired_at", "owner") if key in info}
    return {"exists": True, "state": state, "info": safe}


def lock_problem(runtime_root, *, probe=None, cmdline=None) -> str:
    """Why a write must be refused now, or ``""`` (stale records do not block)."""
    here = inspect_lock(lock_path(runtime_root), probe=probe, cmdline=cmdline)
    if here["state"] in ("active", "unknown"):
        info = here["info"]
        who = info.get("job_id") or info.get("purpose") or "另一个任务"
        pid = info.get("pid")
        return (f"maintenance_busy: {LOCK_NAME} 被 {who} 持有"
                + (f"（pid={pid}）" if pid else "（记录不可识别，保守拒绝）"))
    return ""


def _create_record(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except (OSError, NotImplementedError):
        pass
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise


class _Lock:
    """One file lock with atomic create, stale takeover and reentrant depth."""

    def __init__(self, path: Path, *, job_id: str, purpose: str,
                 allow_reentrant: bool = False, clock=time.time,
                 probe=None, cmdline=None) -> None:
        self.path = Path(path)
        self.job_id = str(job_id or "")
        self.purpose = str(purpose or "config")
        self.allow_reentrant = bool(allow_reentrant)
        self.clock = clock
        self.probe = probe
        self.cmdline = cmdline
        self.depth = 0
        self.info: dict = {}

    def _key(self) -> str:
        try:
            return str(self.path.resolve())
        except (OSError, ValueError):
            return str(self.path)

    def acquire(self) -> dict:
        if self.depth:
            self.depth += 1
            return self.info
        held = getattr(_TLS, "held", None)
        if held is None:
            held = {}
            _TLS.held = held
        key = self._key()
        if key in held:
            if not self.allow_reentrant:
                raise LockBusy(f"maintenance_busy: {self.path.name} 已被持有",
                               held[key][1])
            held[key][0] += 1
            self.depth = 1
            self.info = held[key][1]
            return self.info
        record = {
            "job_id": self.job_id or f"config-{os.getpid()}-{int(self.clock())}",
            "pid": os.getpid(), "purpose": self.purpose,
            "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())),
            "cmdline_hash": _identity_hash(),
            "owner": {"pid": os.getpid(), "cmdline_hash": _identity_hash()},
        }
        for attempt in range(2):
            try:
                _create_record(self.path, record)
                held[key] = [1, record]
                self.depth = 1
                self.info = record
                return record
            except FileExistsError:
                here = inspect_lock(self.path, probe=self.probe,
                                    cmdline=self.cmdline)
                if attempt == 0 and here["state"] == "stale":
                    try:
                        self.path.unlink()
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise LockBusy(
                            f"maintenance_busy: 残留锁 {self.path.name} 无法清理："
                            f"{type(exc).__name__}") from None
                    continue
                raise LockBusy(
                    lock_problem(self.path.parent, probe=self.probe,
                                 cmdline=self.cmdline)
                    or f"maintenance_busy: {self.path.name} 已被持有",
                    here.get("info") or {}) from None
        raise LockBusy(f"maintenance_busy: 无法取得 {self.path.name}")

    def release(self) -> None:
        if self.depth <= 0:
            return
        self.depth -= 1
        if self.depth:
            return
        held = getattr(_TLS, "held", None) or {}
        entry = held.get(self._key())
        if entry is None:
            return
        entry[0] -= 1
        if entry[0] > 0:
            return
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        held.pop(self._key(), None)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_exc):
        self.release()
        return False

def maintenance_lock(runtime_root, *, job_id="", purpose="config",
                     allow_reentrant=False, clock=time.time, probe=None,
                     cmdline=None):
    """Context manager for ``<runtime_root>/maintenance.lock``."""
    return _Lock(lock_path(runtime_root), job_id=job_id, purpose=purpose,
                 allow_reentrant=allow_reentrant, clock=clock, probe=probe,
                 cmdline=cmdline)


def config_busy(root, doc=None, *, engine_ctx=None, runtime_root=None,
                probe=None, cmdline=None) -> str:
    """``""`` when configuration writes may proceed, else ``maintenance_busy``."""
    base = runtime_paths.state_root(root, doc, engine_ctx=engine_ctx,
                                    override=runtime_root)
    return lock_problem(base, probe=probe, cmdline=cmdline)


def acquire_config_lock(root, doc=None, *, engine_ctx=None, runtime_root=None,
                        job_id="", purpose="config", allow_reentrant=True,
                        clock=time.time):
    base = runtime_paths.state_root(root, doc, engine_ctx=engine_ctx,
                                    override=runtime_root)
    return maintenance_lock(base, job_id=job_id, purpose=purpose,
                            allow_reentrant=allow_reentrant, clock=clock)


def normalized_target(target) -> Path:
    """Absolute target with its existing parent resolved (before normcase)."""
    raw = Path(os.path.expanduser(str(target)))
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    parent = raw.parent.resolve()
    return parent / raw.name


def target_lock_path(target) -> Path:
    """The sibling ``.safkc-target-<hash>.lock`` in the target's parent."""
    normalized = normalized_target(target)
    key = os.path.normcase(str(normalized))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    return normalized.parent / f"{TARGET_PREFIX}{digest}.lock"


def target_problem(target, *, allowed_roots=None, env=None) -> str:
    """Why this target cannot be confirmed as a migration destination."""
    normalized = normalized_target(target)
    parent = normalized.parent
    if not parent.is_dir():
        return f"target 父目录不存在：{parent.name or parent}"
    if not os.access(parent, os.W_OK):
        return f"target 父目录不可写：{parent.name or parent}"
    if normalized.exists() and not normalized.is_dir():
        return f"target 不是目录：{normalized.name}"
    roots = allowed_roots
    if roots is None:
        source = os.environ if env is None else env
        text = str(source.get("SAFKC_MIGRATION_DESTINATIONS") or "")
        roots = [p for p in text.split(os.pathsep) if p.strip()] if text else None
    if roots:
        resolved = normalized.resolve()
        allowed = [Path(os.path.expanduser(str(p))).resolve() for p in roots]
        if not any(resolved == item or item in resolved.parents for item in allowed):
            return "target 不在允许迁移目的地内"
    return ""


def _has_runtime(target: Path) -> bool:
    return (target / "config" / "agent.json").exists() or \
        (target / "engine.json").exists() or (target / "data").is_dir()


def _target_doc(target: Path) -> tuple[dict, dict]:
    def read(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    return read(target / "config" / "agent.json"), read(target / "engine.json")


def target_runtime_root(target) -> Path:
    target = Path(target)
    doc, engine = _target_doc(target)
    return runtime_paths.state_root(target, doc, engine_doc=engine)


@contextmanager
def target_locks(target, *, job_id="", purpose="migration",
                 allowed_roots=None, env=None, clock=time.time,
                 lock_cls=None):
    """Hold the target path lock, plus its maintenance lock when it has runtime.

    A clean target is never created to place a lock: the path lock lives in the
    existing, allowed parent. Raises :class:`LockBusy` or :class:`ValueError`
    before anything is written.
    """
    problem = target_problem(target, allowed_roots=allowed_roots, env=env)
    if problem:
        raise ValueError(problem)
    normalized = normalized_target(target)
    factory = lock_cls or _Lock
    with ExitStack() as stack:
        stack.enter_context(factory(
            target_lock_path(normalized), job_id=job_id,
            purpose=f"{purpose}:target-path", clock=clock))
        if normalized.is_dir() and _has_runtime(normalized):
            stack.enter_context(factory(
                lock_path(target_runtime_root(normalized)), job_id=job_id,
                purpose=f"{purpose}:runtime", clock=clock))
        yield normalized


__all__ = ["LOCK_NAME", "LockBusy", "TARGET_PREFIX", "acquire_config_lock",
           "config_busy", "inspect_lock", "lock_path", "lock_problem",
           "maintenance_lock", "normalized_target", "read_lock",
           "target_lock_path", "target_locks", "target_problem",
           "target_runtime_root"]
