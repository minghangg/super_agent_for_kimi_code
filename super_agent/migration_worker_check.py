"""Plan/revision recheck helpers for migration workers (V4 §7.3)."""
from __future__ import annotations

from pathlib import Path

from . import (
    deployment_manifest,
    deployment_preview,
    migration_job_plan as plan_mod,
    migration_job_store as store_mod,
    workbench_maintenance,
)
from .migration_worker_io import _target_live_problem, _verify_restore_preview


def _plan_core(request: dict, *, source_rev=None, target_fp=None,
               package_hash=None, snapshot=None, package_label=None,
               package=None) -> str:
    core = plan_mod._plan_core(
        kind=request.get("kind"), controller_root=request.get("controller_root"),
        source=request.get("source"), target=request.get("target"),
        package=str(package if package is not None else request.get("package") or ""),
        package_label=(package_label if package_label is not None
                       else request.get("package_label") or ""),
        package_hash=(package_hash if package_hash is not None
                      else request.get("package_hash") or ""),
        retention=request.get("retention") or {},
        remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "",
        include_sensitive=bool(request.get("include_sensitive")),
        source_revisions=(source_rev if source_rev is not None
                          else request.get("source_revisions") or {}),
        target_fp=(target_fp if target_fp is not None
                   else request.get("target_fingerprint") or ""),
        preview_snapshot=(snapshot if snapshot is not None
                          else request.get("preview") or {}))
    return plan_mod._hash(core)


def _recheck(request: dict, base: Path, runtime: Path):
    """``(fresh_preview, problem_code, errors)`` after locks are acquired."""
    kind = request.get("kind")
    remaps = request.get("remaps") or {}
    session_root = request.get("session_root") or ""
    source = Path(request["source"]) if request.get("source") else None
    target = Path(request["target"]) if request.get("target") else None
    if kind == "restore":
        package = Path(request["package"])
        if not deployment_manifest.exists(package):
            return None, "plan_stale", ["迁移包不存在"]
        if store_mod.package_digest(package) != (request.get("package_hash") or ""):
            return None, "plan_stale", ["包内容哈希与预览时不一致：请重新预览"]
        target_problem = workbench_maintenance.target_problem(target)
        if target_problem:
            return None, "target_unusable", [target_problem]
        if store_mod.target_fingerprint(target) != (
                request.get("target_fingerprint") or "clean"):
            return None, "plan_stale", ["目标根在预览后发生变化：请重新预览"]
        fresh = _verify_restore_preview(package, target, request)
        if not fresh.get("ok"):
            return None, "plan_stale", ["重算预览未通过："] + list(
                fresh.get("errors") or [])
        digest = _plan_core(request, source_rev={}, target_fp="clean",
                            package_hash=store_mod.package_digest(package),
                            snapshot=plan_mod._preview_snapshot(fresh))
        if digest != request.get("plan_hash"):
            return None, "plan_stale", ["规范化计划与预览时不一致：请重新预览"]
        return fresh, "", []
    if source is None or not source.is_dir():
        return None, "plan_stale", ["source 根不存在"]
    rev = store_mod.control_revisions(source)
    fp = store_mod.target_fingerprint(target) if target is not None else ""
    digest = _plan_core(request, source_rev=rev, target_fp=fp)
    if digest != request.get("plan_hash"):
        return None, "plan_stale", ["source/target 在预览后发生变化：请重新预览"]
    return None, "", []


def _recheck_after_stop(request: dict) -> list[str]:
    if request.get("kind") not in ("export", "clone"):
        return []
    source = Path(request["source"])
    if not source.is_dir():
        return ["source 根不存在"]
    if store_mod.control_revisions(source) != (request.get("source_revisions") or {}):
        return ["source 控制文件在预览后发生变化：请重新预览"]
    return []


def _prepare_clone_restore(request: dict, package: Path, target: Path):
    if store_mod.target_fingerprint(target) != "clean":
        return None, "plan_stale", ["目标根在预览后发生变化：请重新预览"]
    live_problem = _target_live_problem(target)
    if live_problem:
        return None, "engine_live", [live_problem]
    fresh = _verify_restore_preview(package, target, request)
    if not fresh.get("ok"):
        return None, "preview_refused", list(fresh.get("errors") or [])
    return fresh, "", []


def _restart_after_failure(job_path, status, source, source_was_running,
                           kind, restart_hook) -> dict:
    if not (source_was_running and kind in ("export", "clone")):
        return {}
    restart = restart_hook(source)
    extra = {"source_restarted": bool(restart.get("ok")), "restart": restart}
    if not restart.get("ok"):
        status["manual_needed"] = True
        extra["manual_error"] = "source 重启失败，需人工检查 source 根"
    return extra


__all__ = ["_plan_core", "_prepare_clone_restore", "_recheck", "_recheck_after_stop", "_restart_after_failure"]
