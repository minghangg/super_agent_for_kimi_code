"""Worker side-effect steps: stop/restart source, export, restore, rollback."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from . import (
    deployment_external as external_mod,
    deployment_manifest,
    deployment_preview,
    launcher_stop,
    migration,
    migration_job_store as store_mod,
    migration_restore,
    migration_start,
    platform_parts,
    workbench_engine_config as engine_mod,
    workbench_maintenance,
    workbench_runtime_paths as runtime_paths,
)
from .workbench_backup_create import live_engine
from .workbench_result import result


def _source_runtime(source: Path, base: Path, runtime: Path) -> Path:
    if Path(source).resolve() == Path(base).resolve():
        return Path(runtime)
    return store_mod.controller_runtime_root(source)


def _stop_source(source: Path, source_runtime: Path) -> dict:
    holder = live_engine(Path(source))
    if not holder:
        return {"ok": True, "stopped": False, "was_running": False,
                "reason": "not_running"}
    out = launcher_stop.stop(source_runtime, wait_s=30)
    ok = bool(out.get("ok") and out.get("stopped"))
    return {"ok": ok, "stopped": ok, "was_running": True,
            "reason": str(out.get("reason") or out.get("status") or "")[:300],
            "status": out.get("status")}


def _source_documents(source: Path) -> tuple[dict, dict]:
    base = Path(source).resolve()
    doc, _ = engine_mod.read_document(base / "config" / "agent.json")
    ctx = engine_mod.resolve(base)
    engine_doc, _ = engine_mod.read_document(ctx.get("abs_path") or base / "engine.json")
    return doc, engine_doc


def _source_paths(source: Path, doc: dict) -> dict:
    base = Path(source).resolve()
    ctx = engine_mod.resolve(base)
    from . import deployment_external as external_mod

    paths = external_mod.active_paths(base, doc, ctx)
    out = {"engine": str(ctx.get("abs_path") or base / "engine.json"),
           "allowlist": str(paths["allowlist"])}
    roles = paths.get("roles")
    if roles and Path(roles).is_file():
        out["roles"] = str(roles)
    return out


def _restart_source(source: Path, *, spec: dict | None = None,
                    wait_s: float = 12.0) -> dict:
    """Best effort restart after a failed/aborted migration; reports failure."""
    base = Path(source).resolve()
    if spec is None:
        doc, engine_doc = _source_documents(base)
        paths = _source_paths(base, doc)
        spec = migration_start.start_spec(
            base, {"config/agent.json": doc, "engine.json": engine_doc},
            paths=paths)
    env = migration_start.clean_env()
    env.update(spec.get("env") or {})
    repo = str(Path(__file__).resolve().parents[1])
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True, "env": env,
              "cwd": repo}
    from . import platform_parts
    kwargs.update(platform_parts.subproc.graceful_kwargs())
    try:
        proc = subprocess.Popen(spec["argv"], **kwargs)  # noqa: S603
    except OSError as exc:
        return {"ok": False, "error": f"restart_failed:{type(exc).__name__}"}
    runtime = _spec_runtime(spec)
    health = runtime / "health.json"
    deadline = time.monotonic() + float(wait_s)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return {"ok": False, "error": "restart_exited"}
        snap = store_mod._read_json(health) or {}
        if snap.get("running") is True:
            return {"ok": True, "pid": proc.pid}
        time.sleep(0.2)
    return {"ok": False, "error": "restart_timeout", "pid": proc.pid}


def _export_package(source: Path, job_path: Path, request: dict,
                    hooks=None) -> dict:
    parent = job_path / "packages"
    out = migration.export(
        source, out=parent,
        include_sensitive=bool(request.get("include_sensitive")),
        history_days=(request.get("retention") or {}).get("history_days"),
        artifact_days=(request.get("retention") or {}).get("artifact_days"))
    if not out.get("ok"):
        return out
    package = Path(out["evidence"]["package"])
    verify = deployment_manifest.verify(package)
    if not verify.get("ok"):
        return result("migration_export", ok=False, code="package_invalid",
                      errors=list(verify.get("problems") or ["包校验失败"]))
    final = job_path / "package"
    if final.exists():
        shutil.rmtree(final, ignore_errors=True)
    shutil.move(str(package), str(final))
    digest = store_mod.package_digest(final)
    return {"ok": True, "package": str(final), "package_hash": digest,
            "source_out": out}


def _safe_result(out: dict) -> dict:
    ev = out.get("evidence") or {}
    body = {"ok": bool(out.get("ok")), "code": out.get("code") or "ok"}
    for key in ("moved", "skipped", "postcheck", "identical_count", "files",
                "rewritten_files", "config_changes", "conflicts", "unresolved",
                "retention", "package_hash"):
        if key in ev:
            body[key] = ev[key]
    return body


def _package_ref(package: Path, runtime: Path) -> str:
    try:
        return package.resolve().relative_to(runtime.resolve()).as_posix()
    except (ValueError, OSError):
        return store_mod.safe_label(runtime, package)


def _target_live_problem(target: Path) -> str:
    holder = live_engine(Path(target))
    if holder:
        return f"目标根有引擎在跑（pid={holder.get('pid')}）：不能恢复"
    return ""


def _target_lock(target: Path, job_id: str):
    return workbench_maintenance.target_locks(target, job_id=job_id,
                                              purpose="migration")


def _restore_target(package: Path, target: Path, preview: dict, request: dict,
                    hooks=None) -> dict:
    live_problem = _target_live_problem(target)
    if live_problem:
        return result("migration_restore", ok=False, code="engine_live",
                      errors=[live_problem])
    return migration.restore(
        package, target, yes=True, remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "", _preview=preview,
        _locked=True)


def _pre_snapshot(target: Path, package: Path, request: dict) -> dict:
    built = deployment_preview.restore_plan(
        package, target, remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "")
    paths = [row["target_path"] for row in built.get("rows") or []]
    files = {path for path in paths if Path(path).is_file()}
    dirs = set()
    for path in paths:
        node = Path(path).parent
        base = Path(target).resolve()
        try:
            node.resolve().relative_to(base)
        except (ValueError, OSError):
            continue
        while node != base and not node.exists():
            dirs.add(str(node))
            node = node.parent
        if node != base and node.exists():
            dirs.add(str(node))
    target_dir = Path(target)
    existed = target_dir.exists()
    empty_before = existed and target_dir.is_dir() and not any(target_dir.iterdir())
    return {"target_existed": existed, "target_was_empty": empty_before,
            "pre_files": sorted(files), "preexisting_outside": sorted(
                path for path in paths if Path(path).exists()
                and not _inside(path, target_dir)),
            "preexisting_outside_files": sorted(
                path for path in paths if Path(path).is_file()
                and not _inside(path, target_dir))}


def _inside(path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _rollback_target(target: Path, package: Path, request: dict,
                     snap: dict) -> dict:
    """Undo a clean-target restore: remove only paths that did not exist."""
    target = Path(target)
    built = deployment_preview.restore_plan(
        package, target, remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "")
    removed, leftovers = [], []
    pre_files = set(snap.get("pre_files") or [])
    pre_outside = set(snap.get("preexisting_outside_files") or [])
    for row in built.get("rows") or []:
        path = Path(row["target_path"])
        if str(path) in pre_files or str(path) in pre_outside:
            continue
        try:
            if path.is_file():
                path.unlink()
                removed.append(row["label"])
        except OSError:
            leftovers.append(row["label"])
    for row in built.get("rows") or []:
        path = Path(row["target_path"])
        if _inside(path, target):
            continue
        parent = path.parent
        while parent != parent.parent and not _inside(parent, target):
            if parent.exists() and parent.is_dir() and not any(parent.iterdir()):
                try:
                    parent.rmdir()
                    removed.append(parent.name)
                except OSError:
                    break
            else:
                break
            parent = parent.parent
    if target.exists():
        if snap.get("target_existed"):
            if snap.get("target_was_empty"):
                for item in sorted(target.iterdir(), reverse=True):
                    try:
                        if item.is_dir():
                            shutil.rmtree(item)
                        else:
                            item.unlink()
                        removed.append(item.name)
                    except OSError:
                        leftovers.append(item.name)
        else:
            try:
                shutil.rmtree(target)
                removed.append(str(target))
            except OSError:
                leftovers.append(str(target))
    return {"ok": not leftovers, "removed": removed, "leftovers": leftovers,
            "manual_needed": bool(leftovers)}


def _verify_restore_preview(package: Path, target: Path, request: dict) -> dict:
    return deployment_preview.preview(
        package, target, remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "")


def _spec_runtime(spec: dict) -> Path:
    argv = list(spec.get("argv") or [])
    if "--state-dir" in argv:
        index = argv.index("--state-dir")
        if index + 1 < len(argv):
            return Path(argv[index + 1])
    env = spec.get("env") or {}
    root = Path(env.get("SAFKC_WORKBENCH") or ".")
    return runtime_paths.state_root(root, {}, engine_doc={})





__all__ = ["_export_package", "_inside", "_package_ref", "_pre_snapshot", "_restart_source", "_restore_target", "_rollback_target", "_safe_result", "_source_documents", "_source_paths", "_source_runtime", "_spec_runtime", "_stop_source", "_target_live_problem", "_target_lock", "_verify_restore_preview"]
