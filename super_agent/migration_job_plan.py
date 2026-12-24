"""Preview/confirm/spawn plan logic for migration jobs (V4 §7.3)."""
from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from . import deployment_external as external_mod
from . import deployment_manifest as manifest_mod
from . import deployment_plan as plan_mod
from . import deployment_preview
from . import migration
from . import workbench_config_bindings as m2bindings
from . import workbench_maintenance
from . import workbench_runtime_paths as runtime_paths
from .migration_job_store import (
    JOBS_DIR, _SAFE_RE, _canon, _doc_at, _event, _hash,
    _read_json, _sha_file, _write_json, controller_runtime_root,
    control_revisions, job_dir, jobs_root, package_digest, query_command,
    read_status, safe_label, target_fingerprint,
)
from .workbench_result import result

PLAN_VERSION = 1
KINDS = ("export", "restore", "clone")


def _resolve_package(controller_root, package, *, require_allowed=False,
                     env=None):
    text = str(package or "").strip()
    if not text:
        return None, "", "缺少迁移包（--package）"
    candidate = Path(os.path.expanduser(text))
    roots = runtime_paths.import_roots(controller_root, env=env)
    attempts = []
    if candidate.is_absolute():
        attempts.append(candidate)
    else:
        attempts.append(Path(controller_root) / candidate)
        for allow in roots:
            attempts.append(allow / candidate)
            parts = candidate.parts
            if parts and parts[0] == allow.name and len(parts) > 1:
                attempts.append(allow.joinpath(*parts[1:]))
    for attempt in attempts:
        if not attempt.is_dir() or not manifest_mod.exists(attempt):
            continue
        resolved = attempt.resolve()
        if require_allowed:
            allowed = [allow.resolve() for allow in roots]
            if not any(resolved == allow or allow in resolved.parents
                       for allow in allowed):
                continue
        label = safe_label(controller_root, resolved)
        return resolved, label, ""
    if require_allowed:
        return None, "", "只允许 import roots（backups/incoming）内的迁移包"
    return None, "", f"迁移包不存在或不是目录：{candidate.name or 'package'}"



def _preview_snapshot(preview: dict) -> dict:
    ev = preview.get("evidence") or {}
    return {
        "conflicts": ev.get("conflicts") or [],
        "unresolved": ev.get("unresolved") or [],
        "rewritten_files": ev.get("rewritten_files") or [],
        "config_changes": ev.get("config_changes") or [],
        "external_members": ev.get("external_members") or [],
        "path_targets": ev.get("path_targets") or {},
        "mode": ev.get("mode"),
        "files": ev.get("files"),
        "projects": ev.get("projects") or [],
        "auth_files": ev.get("auth_files") or 0,
        "contains_credentials": bool(ev.get("contains_credentials")),
        "retention": ev.get("retention") or {},
    }



def _clean_problem(target) -> str:
    path = Path(str(target))
    if not path.exists():
        return ""
    if not path.is_dir():
        return "target 不是目录"
    if any(path.iterdir()):
        return "一键迁移只接受空或不存在的目标根（已有部署请选择新目标根）"
    return ""



def _plan_core(*, kind, controller_root, source, target, package, package_label,
               package_hash, retention, remaps, session_root,
               include_sensitive, source_revisions, target_fp,
               preview_snapshot) -> dict:
    return {
        "kind": kind, "controller_root": str(controller_root),
        "source": str(source or ""), "target": str(target or ""),
        "package": str(package or ""), "package_label": package_label,
        "package_hash": package_hash, "retention": retention,
        "remaps": {key: remaps[key] for key in sorted(remaps or {})},
        "session_root": session_root,
        "include_sensitive": bool(include_sensitive),
        "source_revisions": source_revisions,
        "target_fingerprint": target_fp,
        "preview": preview_snapshot,
    }



def _parse_remaps(remaps):
    table, problem = m2bindings.parse_remap(remaps)
    if problem:
        return None, problem
    try:
        external_mod.split_remaps(table)
    except ValueError as exc:
        return None, str(exc)
    return table, ""



def _new_job_id() -> str:
    return "mig-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + \
        secrets.token_hex(3)



def preview_job(controller_root, *, kind="export", source=None, target=None,
                package=None, remaps=None, session_root="",
                include_sensitive=False, history_days=None, artifact_days=None,
                runtime_root=None, env=None, require_allowed_package=False) -> dict:
    """Fix plan inputs, persist a previewed job and return its plan token."""
    from . import workbench_engine_config as engine_mod

    kind = str(kind or "").strip().lower()
    if kind not in KINDS:
        return result("migration_job_preview", ok=False, code="bad_kind",
                      errors=[f"kind 只能是 {'/'.join(KINDS)}"])
    base = Path(str(controller_root or "")).expanduser()
    if not str(controller_root or "").strip() or not base.is_dir():
        return result("migration_job_preview", ok=False, code="root_missing",
                      errors=["controller_root 不存在或不是目录"])
    base = base.resolve()
    runtime = controller_runtime_root(base, runtime_root)
    retention = {"history_days": 30 if history_days is None else history_days,
                 "artifact_days": 7 if artifact_days is None else artifact_days}
    for key, value in retention.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return result("migration_job_preview", ok=False, code="bad_window",
                          errors=[f"{key} 必须是非负整数"])
    table, problem = _parse_remaps(remaps)
    if problem:
        return result("migration_job_preview", ok=False, code="bad_remap",
                      errors=[problem])
    src = Path(str(source or "")).expanduser() if source else None
    if kind in ("export", "clone"):
        src = (src or base)
        src = src if src.is_absolute() else base / src
        if src.resolve() != base:
            return result("migration_job_preview", ok=False,
                          code="controller_mismatch",
                          errors=["源机导出/同机迁移的 controller_root 必须是 source 根"])
        if not src.is_dir():
            return result("migration_job_preview", ok=False, code="source_missing",
                          errors=["source 目录不存在"])
        src = src.resolve()
    dst = None
    if kind in ("restore", "clone"):
        if not str(target or "").strip():
            return result("migration_job_preview", ok=False, code="target_required",
                          errors=["需要 target 根"])
        dst = Path(str(target)).expanduser()
        dst = dst if dst.is_absolute() else base / dst
        dst = dst.resolve() if dst.exists() else (dst.parent.resolve() / dst.name)
        problem = workbench_maintenance.target_problem(dst, env=env)
        if problem:
            return result("migration_job_preview", ok=False, code="target_unusable",
                          evidence={"target": safe_label(base, dst)},
                          errors=[problem])
    pkg, pkg_label, pkg_hash, pkg_path = None, "", "", ""
    preview = None
    if kind == "restore":
        pkg, pkg_label, problem = _resolve_package(
            base, package, require_allowed=require_allowed_package, env=env)
        if pkg is None:
            return result("migration_job_preview", ok=False,
                          code="package_invalid", errors=[problem])
        preview = deployment_preview.preview(pkg, dst, remaps=table,
                                             session_root=session_root)
        if not preview.get("ok"):
            ev = _preview_snapshot(preview)
            return result("migration_job_preview", ok=False,
                          code=preview.get("code") or "preview_refused",
                          evidence={"conflicts": ev["conflicts"],
                                    "unresolved": ev["unresolved"],
                                    "rewritten_files": ev["rewritten_files"],
                                    "config_changes": ev["config_changes"]},
                          errors=list(preview.get("errors") or []),
                          warnings=list(preview.get("warnings") or []))
        if _clean_problem(dst):
            ev = _preview_snapshot(preview)
            return result("migration_job_preview", ok=False,
                          code="target_not_clean",
                          evidence={"conflicts": ev["conflicts"],
                                    "unresolved": ev["unresolved"],
                                    "rewritten_files": ev["rewritten_files"]},
                          errors=[_clean_problem(dst)])
        pkg_hash = package_digest(pkg)
        pkg_path = str(pkg)
    if kind == "clone" and _clean_problem(dst):
        return result("migration_job_preview", ok=False, code="target_not_clean",
                      errors=[_clean_problem(dst)])
    src_rev = control_revisions(src, env=env) if kind in ("export", "clone") else {}
    target_fp = target_fingerprint(dst) if dst is not None else ""
    snapshot = _preview_snapshot(preview) if preview is not None else {}
    core = _plan_core(
        kind=kind, controller_root=base, source=src, target=dst,
        package=pkg_path, package_label=pkg_label, package_hash=pkg_hash,
        retention=retention, remaps=table, session_root=session_root,
        include_sensitive=bool(include_sensitive), source_revisions=src_rev,
        target_fp=target_fp, preview_snapshot=snapshot)
    plan_hash = _hash(core)
    job_id = _new_job_id()
    token = secrets.token_urlsafe(24)
    job_path = job_dir(base, job_id, runtime)
    job_path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(job_path, 0o700)
    except OSError:
        pass
    plan = {**core, "schema_version": PLAN_VERSION, "job_id": job_id,
            "plan_hash": plan_hash, "created_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "plan_token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest()}
    _write_json(job_path / "plan.json", plan)
    status = _initial_status(plan, base, state="previewed")
    _write_json(job_path / "status.json", status)
    _event(job_path, "previewed", state="previewed", kind=kind,
           plan_hash=plan_hash)
    query = query_command(base, job_id)
    evidence = {**(plan.get("preview") or {}), **_public_plan(plan),
                "job_id": job_id, "plan_token": token,
                "plan_hash": plan_hash, "query_command": query,
                "source_label": status.get("source_label", ""),
                "target_label": status.get("target_label", ""),
                "package_label": status.get("package_label", ""),
                "package_hash": plan["package_hash"]}
    return result("migration_job_preview", code="previewed", evidence=evidence,
                  warnings=["preview 未写入 source/target；confirm 后才启动 worker"])



def _public_plan(plan: dict) -> dict:
    return {key: plan.get(key) for key in (
        "kind", "retention", "remaps", "session_root", "include_sensitive",
        "package_hash", "source_revisions")}



def _initial_status(plan: dict, controller_root, state="previewed") -> dict:
    base = Path(controller_root)
    return {
        "schema_version": 1, "job_id": plan["job_id"], "kind": plan["kind"],
        "state": state, "plan_hash": plan["plan_hash"],
        "package_hash": plan.get("package_hash", ""),
        "source_label": safe_label(base, plan.get("source") or ""),
        "target_label": safe_label(base, plan.get("target") or ""),
        "package_label": plan.get("package_label", ""),
        "retention": plan.get("retention") or {},
        "include_sensitive": bool(plan.get("include_sensitive")),
        "remaps": {key: (value if not ("/" in str(value) or "\\" in str(value)
                                      or ":" in str(value))
                         else safe_label(base, value))
                   for key, value in (plan.get("remaps") or {}).items()},
        "created_at": plan.get("created_at") or time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "steps": [{"state": state, "at": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}],
        "history": [], "error": "", "errors": [], "code": "",
        "manual_needed": False, "rollback": {}, "postcheck": {}, "result": {},
        "completion_receipt": "", "target_page_url": "",
    }















__all__ = ["_clean_problem", "_initial_status", "_parse_remaps", "_plan_core", "_preview_snapshot", "_public_plan", "_resolve_package", "preview_job"]
