"""Confirm/spawn/status entry points for migration jobs (V4 §7.3)."""
from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from .migration_job_store import (
    _read_json, _write_json, _event, controller_runtime_root, job_dir,
    query_command, read_status,
)
from .workbench_result import result

PLAN_VERSION = 1


def confirm_job(controller_root, job_id, plan_token, *, runtime_root=None,
                launch=True) -> dict:
    base = Path(str(controller_root or "")).expanduser().resolve()
    runtime = controller_runtime_root(base, runtime_root)
    try:
        job_path = job_dir(base, job_id, runtime)
    except ValueError as exc:
        return result("migration_job_confirm", ok=False, code="bad_job_id",
                      errors=[str(exc)])
    plan = _read_json(job_path / "plan.json")
    status = _read_json(job_path / "status.json")
    if plan is None or status is None:
        return result("migration_job_confirm", ok=False, code="job_missing",
                      errors=["任务不存在：先 preview"])
    given = hashlib.sha256(str(plan_token or "").encode("utf-8")).hexdigest()
    if not secrets.compare_digest(given, str(plan.get("plan_token_hash") or "")):
        return result("migration_job_confirm", ok=False, code="plan_invalid",
                      errors=["plan_token 不匹配：请重新预览"])
    if status.get("state") != "previewed":
        return result("migration_job_confirm", ok=False, code="bad_state",
                      errors=[f"任务状态不是 previewed，当前 {status.get('state')!r}"])
    request = {key: plan.get(key) for key in (
        "job_id", "kind", "controller_root", "source", "target", "package",
        "package_label", "package_hash", "retention", "remaps", "session_root",
        "include_sensitive", "source_revisions", "target_fingerprint",
        "preview", "plan_hash")}
    request["schema_version"] = PLAN_VERSION
    _write_json(job_path / "request.json", request)
    status["state"] = "confirmed"
    status["confirmed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status["steps"].append({"state": "confirmed", "at": status["confirmed_at"]})
    _write_json(job_path / "status.json", status)
    _event(job_path, "confirmed", state="confirmed")
    worker_pid = None
    if launch:
        try:
            worker_pid = spawn_worker(base, job_id, runtime)
        except OSError as exc:
            status.update(state="failed", code="launch_failed",
                          error=f"worker 启动失败：{type(exc).__name__}")
            _write_json(job_path / "status.json", status)
            _event(job_path, "failed", code="launch_failed")
            return result("migration_job_confirm", ok=False,
                          code="launch_failed", errors=[status["error"]])
    query = query_command(base, job_id)
    return result("migration_job_confirm", code="confirmed",
                  evidence={"job_id": job_id, "state": "confirmed",
                            "plan_hash": plan["plan_hash"],
                            "worker_pid": worker_pid,
                            "query_command": query})


def spawn_worker(controller_root, job_id, runtime_root) -> int:
    """Start ``python -m super_agent.migration_worker`` detached."""
    job_path = job_dir(controller_root, job_id, runtime_root)
    log_path = job_path / "worker.log"
    argv = [sys.executable, "-m", "super_agent.migration_worker",
            "--root", str(Path(controller_root).resolve()), "--job", str(job_id),
            "--runtime-root", str(Path(runtime_root).resolve())]
    from . import platform_parts

    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True}
    if platform_parts.is_windows():
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | \
            getattr(subprocess, "DETACHED_PROCESS", 0)
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)  # noqa: S603
    try:
        os.chmod(log_path, 0o600)
    except OSError:
        pass
    return int(proc.pid)


def status_job(controller_root, job_id, *, runtime_root=None) -> dict:
    status = read_status(controller_root, job_id, runtime_root=runtime_root)
    if status is None:
        return result("migration_job_status", ok=False, code="job_missing",
                      errors=["该 controller 下没有这个任务"])
    return result("migration_job_status", evidence=status)


def run_job(controller_root, job_id, *, runtime_root=None, hooks=None) -> dict:
    """Run one confirmed job inline (used by the worker module and tests)."""
    from . import migration_worker

    return migration_worker.run_job(controller_root, job_id,
                                    runtime_root=runtime_root, hooks=hooks)


__all__ = ["confirm_job", "run_job", "spawn_worker", "status_job"]
