"""Execute one confirmed migration job: locks, state machine, postcheck."""
from __future__ import annotations

import time
from contextlib import ExitStack
from pathlib import Path

from . import (
    migration_job_store as store_mod,
    workbench_engine_config as engine_mod,
    workbench_maintenance,
    workbench_runtime_paths as runtime_paths,
)
from .workbench_backup_create import live_engine
from .migration_job_store import (
    _event, _read_json, _write_json, controller_runtime_root, job_dir,
    jobs_root, safe_label, write_receipt,
)
from .migration_worker_check import (
    _plan_core, _prepare_clone_restore, _recheck, _recheck_after_stop,
    _restart_after_failure,
)
from .migration_worker_io import (
    _export_package, _package_ref, _pre_snapshot, _restart_source,
    _restore_target, _rollback_target, _safe_result, _source_runtime,
    _stop_source, _target_lock, _verify_restore_preview,
)
from .migration_worker_post import _start_and_wait, _stop_target
from .workbench_result import result

_HOOK_ATTRS = {"stop_source": "_stop_source", "export_package": "_export_package",
               "restore_target": "_restore_target", "start_target": "_start_and_wait",
               "rollback_target": "_rollback_target",
               "restart_source": "_restart_source"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _status_path(job_path: Path) -> Path:
    return job_path / "status.json"


def _read(path: Path):
    return store_mod._read_json(path)


def _set_state(job_path: Path, status: dict, state: str, **fields) -> None:
    status.update(fields)
    status["state"] = state
    status.setdefault("steps", []).append({"state": state, "at": _now()})
    store_mod._write_json(_status_path(job_path), status)
    store_mod._event(job_path, state, state=state, **{
        key: value for key, value in fields.items()
        if key in ("code", "step", "manual_needed")})


def _fail(job_path: Path, status: dict, code: str, errors, **fields) -> dict:
    rows = [str(line)[:400] for line in (errors or []) if line]
    msg = "；".join(rows)[:600]
    _set_state(job_path, status, "failed", code=code, error=msg,
               errors=rows[:20], **fields)
    return result("migration_job", ok=False, code=code, evidence=status,
                  errors=rows[:20])


def _hook(hooks, name, default):
    if isinstance(hooks, dict) and callable(hooks.get(name)):
        return hooks[name]
    try:
        from . import migration_worker as facade

        found = getattr(facade, "_HOOK_ATTRS", {}).get(name, "")
        target = getattr(facade, found, None) if found else None
        if callable(target):
            return target
    except (ImportError, AttributeError):
        pass
    return default


def run_job(controller_root, job_id, *, runtime_root=None, hooks=None) -> dict:
    """Execute one confirmed job; all transitions are persisted in status.json."""
    base = Path(str(controller_root)).expanduser().resolve()
    runtime = store_mod.controller_runtime_root(base, runtime_root)
    try:
        job_path = store_mod.job_dir(base, job_id, runtime)
    except ValueError as exc:
        return result("migration_job", ok=False, code="bad_job_id",
                      errors=[str(exc)])
    status = _read(_status_path(job_path))
    request = _read(job_path / "request.json")
    if status is None or request is None:
        return result("migration_job", ok=False, code="job_missing",
                      errors=["任务或请求文件不存在"])
    if status.get("state") in ("completed", "failed"):
        return result("migration_job", ok=(status.get("state") == "completed"),
                      code=status.get("code") or status.get("state"),
                      evidence=status, errors=status.get("errors") or [])
    if status.get("state") != "confirmed":
        return _fail(job_path, status, "bad_state",
                     [f"worker 只接受 confirmed 任务，当前 {status.get('state')!r}"])
    stop_hook = _hook(hooks, "stop_source", _stop_source)
    export_hook = _hook(hooks, "export_package", _export_package)
    restore_hook = _hook(hooks, "restore_target", _restore_target)
    start_hook = _hook(hooks, "start_target", _start_and_wait)
    rollback_hook = _hook(hooks, "rollback_target", _rollback_target)
    restart_hook = _hook(hooks, "restart_source", _restart_source)
    try:
        with ExitStack() as stack:
            stack.enter_context(workbench_maintenance._Lock(
                job_path / "worker.lock", job_id=str(job_id),
                purpose="migration-worker", allow_reentrant=False))
            store_mod.jobs_root(base, runtime).mkdir(parents=True, exist_ok=True)
            stack.enter_context(workbench_maintenance._Lock(
                store_mod.jobs_root(base, runtime) / ".task.lock",
                job_id=str(job_id), purpose="migration-task",
                allow_reentrant=False))
            kind = request.get("kind")
            source = Path(request["source"]) if request.get("source") else None
            target = Path(request["target"]) if request.get("target") else None
            source_runtime = (_source_runtime(source, base, runtime)
                              if source is not None else None)
            source_was_running = bool(live_engine(source)) if source else False
            if source is not None and kind in ("export", "clone"):
                source_doc, _ = engine_mod.read_document(
                    source / "config" / "agent.json")
                ctx = engine_mod.resolve(source)
                try:
                    stack.enter_context(workbench_maintenance.acquire_config_lock(
                        source, source_doc, engine_ctx=ctx,
                        runtime_root=source_runtime, job_id=str(job_id),
                        purpose="migration", allow_reentrant=False))
                except workbench_maintenance.LockBusy as exc:
                    return _fail(job_path, status, "maintenance_busy", [str(exc)])
            normalized_target = None
            if target is not None and kind in ("restore", "clone"):
                try:
                    normalized_target = stack.enter_context(
                        _target_lock(target, str(job_id)))
                except ValueError as exc:
                    return _fail(job_path, status, "target_unusable", [str(exc)])
                except workbench_maintenance.LockBusy as exc:
                    return _fail(job_path, status, "maintenance_busy",
                                 [str(exc)])
            _, code, errors = _recheck(request, base, runtime)
            if code:
                return _fail(job_path, status, code, errors)
            target = normalized_target or target
            restored = False
            moved = False
            snap = {}
            fresh = None
            package = None
            if kind in ("export", "clone"):
                _set_state(job_path, status, "stopping",
                           source_was_running=source_was_running)
                stop = stop_hook(source, source_runtime)
                if not stop.get("ok"):
                    _set_state(job_path, status, "failed", code="stop_failed",
                               error=str(stop.get("reason") or "source stop failed")[:400],
                               errors=[str(stop.get("reason") or "stop_failed")])
                    return result("migration_job", ok=False, code="stop_failed",
                                  evidence=status,
                                  errors=status.get("errors") or [])
                errors = _recheck_after_stop(request)
                if errors:
                    extra = _restart_after_failure(
                        job_path, status, source, source_was_running, kind,
                        restart_hook)
                    return _fail(job_path, status, "plan_stale", errors, **extra)
                _set_state(job_path, status, "exporting")
                exported = export_hook(source, job_path, request)
                if not exported.get("ok"):
                    extra = _restart_after_failure(
                        job_path, status, source, source_was_running, kind,
                        restart_hook)
                    code = str(exported.get("code") or "export_failed")
                    return _fail(job_path, status, code,
                                 list(exported.get("errors") or ["导出失败"]),
                                 **extra)
                package = Path(exported["package"])
                package_hash = exported.get("package_hash") or ""
                status["package_hash"] = package_hash
                status["package_ref"] = _package_ref(package, runtime)
                if kind == "export":
                    status["result"] = {"ok": True, "code": "ok",
                                        "package_hash": package_hash}
                    _set_state(job_path, status, "completed",
                               source_stopped=bool(stop.get("stopped")),
                               source_was_running=source_was_running,
                               completed_at=_now())
                    return result("migration_job", evidence=status)
                errors = _recheck_after_stop(request)
                if errors:
                    extra = _restart_after_failure(
                        job_path, status, source, source_was_running, kind,
                        restart_hook)
                    return _fail(job_path, status, "plan_stale", errors, **extra)
                fresh, code, errors = _prepare_clone_restore(
                    request, package, target)
                if code:
                    extra = _restart_after_failure(
                        job_path, status, source, source_was_running, kind,
                        restart_hook)
                    return _fail(job_path, status, code, errors, **extra)
            else:
                package = Path(request["package"])
                fresh = _verify_restore_preview(package, target, request)
            if kind == "restore" and target is not None and target.exists():
                pass
            _set_state(job_path, status, "restoring")
            snap = _pre_snapshot(target, package, request)
            restore_out = restore_hook(package, target, fresh, request)
            if not restore_out.get("ok"):
                rollback = rollback_hook(target, package, request, snap)
                extra = _restart_after_failure(
                    job_path, status, source, source_was_running, kind,
                    restart_hook)
                if not rollback.get("ok"):
                    status["manual_needed"] = True
                    extra["manual_error"] = "回滚不完整，需人工检查目标根与 source"
                code = str(restore_out.get("code") or "restore_failed")
                return _fail(job_path, status, code,
                             list(restore_out.get("errors") or ["恢复失败"]),
                             rollback=rollback, **extra)
            moved = True
            # Both target locks (path + runtime, when the target has one now).
            target_doc, _ = engine_mod.read_document(
                target / "config" / "agent.json")
            target_runtime = runtime_paths.state_root(
                target, target_doc,
                engine_doc=(engine_mod.read_document(target / "engine.json")[0]))
            try:
                stack.enter_context(workbench_maintenance.acquire_config_lock(
                    target, target_doc, runtime_root=target_runtime,
                    job_id=str(job_id), purpose="migration",
                    allow_reentrant=False))
            except workbench_maintenance.LockBusy as exc:
                rollback = rollback_hook(target, package, request, snap)
                extra = _restart_after_failure(
                    job_path, status, source, source_was_running, kind,
                    restart_hook)
                return _fail(job_path, status, "maintenance_busy", [str(exc)],
                             rollback=rollback, **extra)
            _set_state(job_path, status, "starting")
            started = start_hook(target, package, request)
            if not started.get("ok"):
                _stop_target(target_runtime)
                rollback = rollback_hook(target, package, request, snap)
                extra = _restart_after_failure(
                    job_path, status, source, source_was_running, kind,
                    restart_hook)
                if not rollback.get("ok"):
                    status["manual_needed"] = True
                    extra["manual_error"] = "回滚不完整，需人工检查目标根与 source"
                return _fail(job_path, status,
                             str(started.get("code") or "start_failed"),
                             list(started.get("errors") or ["目标启动失败"]),
                             rollback=rollback, **extra)
            status["result"] = _safe_result(restore_out)
            start_ev = started.get("evidence") or {}
            page_url = str(start_ev.get("page_url") or "")
            postcheck = start_ev.get("postcheck") or {}
            receipt = ""
            if kind in ("restore", "clone"):
                receipt = store_mod.write_receipt(
                    target, job_id=str(job_id),
                    package_hash=status.get("package_hash") or request.get(
                        "package_hash") or "",
                    target_page_url=page_url, postcheck=postcheck,
                    runtime_root=str(target_runtime), state="completed")
                status["completion_receipt"] = store_mod.safe_label(target, receipt)
            _set_state(job_path, status, "completed",
                       target_page_url=page_url, postcheck=postcheck,
                       started_pid=start_ev.get("pid"),
                       source_stopped=source_was_running,
                       source_was_running=source_was_running,
                       completed_at=_now())
            return result("migration_job", evidence=status)
    except workbench_maintenance.LockBusy as exc:
        return _fail(job_path, status, "maintenance_busy", [str(exc)])
    except Exception as exc:  # noqa: BLE001  a worker failure is a reportable state
        return _fail(job_path, status, "worker_failed",
                     [f"{type(exc).__name__}: {str(exc)[:300]}"])


__all__ = ["run_job"]
