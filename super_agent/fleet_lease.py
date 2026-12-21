"""One project, one lease: who may run this runtime root, and is it still healthy (P5-2).

Why a lease on top of ``engine.pid``
------------------------------------
The launcher's ``engine.pid`` answers "some engine owns this directory". It does
not answer the two questions a fleet controller has to ask on restart:

* **is this still my project process, or a stale record whose pid was reused?**
  ``engine.pid`` carries ``cmdline_hash``, and this module compares it against
  the live command line - the same rule ``launcher_stop`` applies before a signal.
* **did the controller that owned it stop supervising?** ``engine.pid`` has no
  heartbeat, so a child that outlived its controller is indistinguishable from a
  healthy one. The lease carries a timestamp and an explicit TTL.

The lease lives in the project's own ``runtime_root`` (never in a shared
directory): one project's controller may not answer for another's process.

States (returned by :func:`assess`)
-----------------------------------
``absent``     no lease and no ``engine.pid``: nothing runs here;
``dead``       a record exists but its pid is provably gone;
``unmanaged``  a live ``engine.pid`` with **no** lease: a process this fleet did
               not start. It is not adopted and must not be duplicated;
``mismatch``   the pid is alive but its command line (or the two records' pids)
               disagree - never adopt, never signal;
``revoked``    the lease was revoked (a stop was asked for); still to be stopped;
``expired``    the lease is past its TTL: the controller stopped heartbeating,
               the child outlived it - reconcile it before starting anything;
``adoptable``  lease fresh (or detached) + pid alive + command line matches +
               both records name one pid: the three checks the card requires;
``unknown``    a probe could not tell. Treated as "do not touch, do not
               duplicate", never as "gone" (``fail_loud.md`` §三).

``assess`` is read-only. It never signals, never spawns and never writes.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

#: The lease file name under a project's runtime root.
LEASE_NAME = "fleet_lease.json"

#: The launcher's own single-instance record, beside the lease.
ENGINE_PID_NAME = "engine.pid"

#: How long a controlled lease stays valid without a heartbeat. Three default
#: controller polls (``HEARTBEAT_S`` = 30 s) so one slow round is not a failure.
DEFAULT_TTL_S = 90.0

#: How often a supervising controller refreshes the lease.
HEARTBEAT_S = 30.0

#: The project-wide fields a lease carries. Extra keys are kept on read so a
#: newer controller cannot be made blind by an older one.
FIELDS = ("project_key", "pid", "cmdline_hash", "generation", "ts", "ttl_s",
          "detached", "controller_pid", "revoked", "revoked_reason")


class LeaseError(RuntimeError):
    """A lease that cannot be written, or a heartbeat that cannot be attributed."""


def lease_path(runtime_root) -> Path:
    return Path(runtime_root) / LEASE_NAME


def engine_pid_path(runtime_root) -> Path:
    return Path(runtime_root) / ENGINE_PID_NAME


def read(runtime_root) -> dict:
    """The lease record, or ``{}``. A broken file is absent, not fatal.

    Callers decide what absent means; answering "no lease" for an unreadable one
    is honest here because :func:`assess` also reads ``engine.pid`` and a live
    process there turns the answer into ``unmanaged`` (refused), not ``absent``.
    """
    try:
        data = json.loads(lease_path(runtime_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_engine_pid(runtime_root) -> dict:
    """The launcher's ``engine.pid`` record, or ``{}``."""
    try:
        data = json.loads(engine_pid_path(runtime_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n",
                   encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def write(runtime_root, record: dict, *, now: float | None = None) -> dict:
    """Write one lease record. ``ts`` defaults to now; ``ttl_s`` to the default."""
    if not isinstance(record, dict):
        raise LeaseError("lease record 必须是对象")
    pid = _positive(record.get("pid"))
    generation = str(record.get("generation") or "").strip()
    if pid is None:
        raise LeaseError(f"lease 需要正整数 pid，实际 {record.get('pid')!r}")
    if not generation:
        raise LeaseError("lease 需要 generation（控制器启动代号）")
    ttl = record.get("ttl_s")
    try:
        ttl_s = float(ttl) if ttl is not None else DEFAULT_TTL_S
    except (TypeError, ValueError):
        raise LeaseError(f"lease.ttl_s 必须是数字，实际 {ttl!r}") from None
    if ttl_s <= 0:
        raise LeaseError(f"lease.ttl_s 必须 > 0，实际 {ttl_s}")
    payload = {key: record[key] for key in FIELDS if key in record}
    payload.update(pid=pid, generation=generation, ttl_s=ttl_s,
                   ts=float(now if now is not None else time.time()),
                   project_key=str(record.get("project_key") or ""),
                   cmdline_hash=str(record.get("cmdline_hash") or ""),
                   detached=bool(record.get("detached", False)),
                   controller_pid=_positive(record.get("controller_pid")))
    _atomic_write(lease_path(runtime_root), payload)
    return payload


def heartbeat(runtime_root, *, pid, generation, now: float | None = None) -> dict:
    """Refresh ``ts`` on the lease **this controller owns**, or raise.

    A heartbeat that lands on somebody else's lease would extend a claim it does
    not own, so a pid or generation mismatch is :class:`LeaseError` - never a
    silent rewrite of the timestamp.
    """
    record = read(runtime_root)
    if not record:
        raise LeaseError("没有 lease 可续（先由控制器写入）")
    if _positive(record.get("pid")) != _positive(pid):
        raise LeaseError(
            f"lease 属于 pid={record.get('pid')}，不能由 pid={pid} 续期")
    if str(record.get("generation") or "") != str(generation or ""):
        raise LeaseError(
            f"lease 属于 generation={record.get('generation')!r}，"
            f"不能由 {generation!r} 续期")
    if record.get("revoked"):
        raise LeaseError("lease 已撤销，不能再续期")
    return write(runtime_root, {**record, "ts": now}, now=now)


def revoke(runtime_root, *, reason: str = "stopped", now: float | None = None) -> dict:
    """Mark the lease revoked, keeping its pid so the stop can still find it."""
    record = read(runtime_root)
    if not record:
        return {}
    record["revoked"] = True
    record["revoked_reason"] = str(reason)
    return write(runtime_root, record, now=now)


def expired(record: dict, *, now: float | None = None,
            ttl_s: float | None = None) -> bool:
    """Explicit expiry: no heartbeat for longer than the lease's own TTL.

    ``detached`` leases are exempt: a one-shot ``fleet start`` exit has no
    supervisor by design, and treating that as expiry would make every second
    start stop a healthy child. A detached lease is still gated by the three
    identity checks in :func:`assess`.
    """
    if not record or record.get("detached"):
        return False
    try:
        ts = float(record.get("ts") or 0)
        ttl = float(ttl_s if ttl_s is not None else
                    (record.get("ttl_s") or DEFAULT_TTL_S))
    except (TypeError, ValueError):
        return True                       # an unusable stamp is not a fresh one
    if ts <= 0 or ttl <= 0:
        return True
    return float(now if now is not None else time.time()) - ts > ttl


def _positive(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _probe_liveness(pid: int):
    from . import pidlock

    return pidlock.process_state(pid)


def _probe_cmdline(pid: int, recorded_hash: str):
    """Tri-state: ``True``/``False``/``None`` (unreadable command line).

    A probe failure is not a mismatch: on 2026-12-14 a transient WMI failure
    made every child read as "mismatch", renewal stopped, and the lease guard
    killed both healthy children one TTL later. "Cannot tell" stays ``None``
    so assess reports ``unknown`` instead.
    """
    from . import pidlock

    return pidlock.matches_record_or_none(pid, recorded_hash)


def assess(runtime_root, *, project_key: str = "", now: float | None = None,
           ttl_s: float | None = None, alive=None, cmdline_ok=None) -> dict:
    """Read-only verdict for one project runtime root (states in the docstring).

    ``alive`` / ``cmdline_ok`` are the two probes, injected by tests. Defaults are
    ``pidlock.process_state`` (three answers: alive / gone / cannot tell) and
    ``pidlock.matches_record_or_none`` (unreadable command line answers ``None``,
    which lands on ``unknown`` - never on ``mismatch``).
    """
    record = read(runtime_root)
    lock = read_engine_pid(runtime_root)
    lease_pid = _positive(record.get("pid"))
    lock_pid = _positive(lock.get("pid"))
    pid = lease_pid or lock_pid
    out = {"state": "absent", "reason": "", "pid": pid, "lease": record,
           "engine_pid": lock}
    if pid is None:
        out["reason"] = "没有 lease，也没有可读的 engine.pid"
        return out
    if record and project_key and str(record.get("project_key") or "") not in (
            "", str(project_key)):
        out.update(state="mismatch",
                   reason=(f"lease 属于项目 {record.get('project_key')!r}，"
                           f"不是 {project_key!r}"))
        return out
    state = (alive or _probe_liveness)(pid)
    if state is False:
        out.update(state="dead", reason=f"pid={pid} 已退出")
        return out
    if state is None:
        out.update(state="unknown",
                   reason=f"pid={pid} 的存活无法判定（探针失败），不采用也不复制")
        return out
    if not record:
        out.update(state="unmanaged",
                   reason=(f"engine.pid 指向活着的 pid={pid}，但没有 lease："
                           f"不是本控制器启动的进程，不采用也不复制"))
        return out
    if lease_pid and lock_pid and lease_pid != lock_pid:
        out.update(state="mismatch",
                   reason=f"lease pid={lease_pid} 与 engine.pid={lock_pid} 不一致")
        return out
    recorded = str(record.get("cmdline_hash") or lock.get("cmdline_hash") or "")
    if not recorded:
        out.update(state="mismatch",
                   reason="记录里没有 cmdline_hash，无法证明身份")
        return out
    matches = (cmdline_ok or _probe_cmdline)(pid, recorded)
    if matches is None:
        out.update(state="unknown",
                   reason=f"pid={pid} 的命令行读不出，身份无法判定，不采用也不复制")
        return out
    if not matches:
        out.update(state="mismatch",
                   reason=f"pid={pid} 的命令行与记录不符（pid 可能被复用）")
        return out
    if record.get("revoked"):
        out.update(state="revoked",
                   reason=f"lease 已撤销（{record.get('revoked_reason') or 'stopped'}），"
                          f"但 pid={pid} 仍在运行")
        return out
    if expired(record, now=now, ttl_s=ttl_s):
        out.update(state="expired",
                   reason=(f"lease 超过 TTL 未续期（ts={record.get('ts')}），"
                           f"子进程仍在运行：先清理再启动"))
        return out
    out.update(state="adoptable", reason=f"pid={pid} 存活、命令行匹配、lease 有效")
    return out


def new_generation(*, now: float | None = None) -> str:
    """A unique controller generation: wall clock plus pid, readable in a log."""
    stamp = time.strftime("%Y%m%d-%H%M%S",
                          time.localtime(now if now is not None else time.time()))
    return f"ctrl-{stamp}-{os.getpid()}"


__all__ = [
    "DEFAULT_TTL_S",
    "ENGINE_PID_NAME",
    "FIELDS",
    "HEARTBEAT_S",
    "LEASE_NAME",
    "LeaseError",
    "assess",
    "engine_pid_path",
    "expired",
    "heartbeat",
    "lease_path",
    "new_generation",
    "read",
    "read_engine_pid",
    "revoke",
    "write",
]
