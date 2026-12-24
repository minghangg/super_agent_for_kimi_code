"""The write half of ``restore``: back up, stage, reconcile, move, roll back (P2-3).

Everything up to the backup *reads*; the backup, marker, staging, hash
reconciliation, move-in and postcheck are the write phase.  External members
resolved by the shared preview plan (``deployment_plan``) are staged beside
root-relative files and land at their remapped targets; rollback removes only
paths this run created.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import deployment_manifest, deployment_preview
from . import workbench_migration_commit as commit
from .migration_start import start_spec
from .store import MIGRATION_MARKER
from .workbench_backup_create import sha256_file
from .workbench_result import result

MARKER_REL = ("data", MIGRATION_MARKER)
STAGE_PREFIX = ".stage-restore-"
ERROR_CAP = 20


def import_package(pkg: Path, dest: Path, shown: dict, *, remaps=None,
                   session_root: str = "", move_in=None, reconcile=None) -> dict:
    """Run the write phase for an already-previewed import; never raises."""
    move_in = move_in or commit.move_in
    reconcile = reconcile or _reconcile
    backup = _backup(dest)
    if not backup["ok"]:
        return backup["result"]
    manifest = deployment_manifest.read(pkg)
    built = deployment_preview.restore_plan(pkg, dest, remaps=remaps,
                                            session_root=session_root)
    stage = dest.parent / f"{STAGE_PREFIX}{os.getpid()}"
    created: list[str] = []
    marker = dest.joinpath(*MARKER_REL)
    failed = _assemble(stage, manifest, built, pkg, shown, backup["path"],
                       reconcile)
    if failed is not None:
        return failed
    try:
        moved, skipped = _place(stage, dest, marker, created, pkg, move_in)
    except OSError as exc:
        return _rollback(stage, dest, marker, created, shown, backup["path"], exc)
    shutil.rmtree(stage, ignore_errors=True)
    _clear(marker)
    return _finish(dest, manifest, built, shown, backup, moved, skipped)


def _finish(dest: Path, manifest: dict, built: dict, shown: dict, backup: dict,
            moved: int, skipped: list[str]) -> dict:
    findings = _postcheck(dest, manifest, built)
    spec = _start_spec(dest, built)
    evidence = {**shown, "moved": moved, "skipped": skipped,
                "backup": backup["path"], "backup_skipped": backup["skipped"],
                "postcheck": findings,
                "start_command": spec["display_command"],
                "start_spec": spec}
    if findings:
        return result("migration_restore", ok=False, code="postcheck_failed",
                      evidence=evidence,
                      errors=capped([f"迁移后复核：{line}" for line in findings]))
    return result("migration_restore", evidence=evidence,
                  warnings=[f"旧目录未删除：{shown.get('package')} 是副本"])


def _docs_for_start(built: dict) -> dict:
    docs = built.get("documents") or {}
    agent = docs.get("config/agent.json") or {}
    engine = docs.get("engine.json") or docs.get("external/engine.json") or {}
    return {"config/agent.json": agent, "engine.json": engine}


def _start_spec(dest: Path, built: dict | None = None) -> dict:
    if built is not None:
        return start_spec(dest, _docs_for_start(built),
                          paths=built.get("path_targets") or {})
    agent, _p = deployment_preview_plan_read(dest / "config" / "agent.json")
    engine, _e = deployment_preview_plan_read(dest / "engine.json")
    return start_spec(dest, {"config/agent.json": agent, "engine.json": engine})


def deployment_preview_plan_read(path: Path):
    from .deployment_plan import read_doc

    return read_doc(path)


def _start_command(dest: Path, built: dict | None = None) -> str:
    """The real launcher command for this deployment, printed and not run."""
    return _start_spec(dest, built)["display_command"]


def _assemble(stage: Path, manifest: dict, built: dict, pkg: Path,
              shown: dict, backup_path: str, reconcile):
    try:
        _stage(stage, manifest, built, pkg)
        reconcile(stage, manifest, built)
    except (OSError, ValueError) as exc:
        shutil.rmtree(stage, ignore_errors=True)
        return result("migration_restore", ok=False, code="stage_failed",
                      evidence={**shown, "backup": backup_path},
                      errors=[f"写暂存区失败，目标未改动：{type(exc).__name__}: {exc}"])
    return None


def _place(stage: Path, dest: Path, marker: Path, created: list[str],
           pkg: Path, move_in) -> tuple[int, list[str]]:
    commit.ensure_dir(marker.parent, created)
    marker.write_text(json.dumps({"package": str(pkg), "target": str(dest)},
                                 ensure_ascii=False), encoding="utf-8")
    created.append(str(marker))
    return move_in(stage, dest, created)


def _rollback(stage: Path, dest: Path, marker: Path, created: list[str],
              shown: dict, backup_path: str, exc: OSError) -> dict:
    shutil.rmtree(stage, ignore_errors=True)
    removed = commit.cleanup(dest, created)
    _clear(marker)
    return result("migration_restore", ok=False, code="import_failed",
                  evidence={**shown, "backup": backup_path,
                            "rolled_back": removed},
                  errors=[(f"导入失败，已回滚（删除本次新建的 {len(removed)} 项）："
                           f"{type(exc).__name__}: {exc}")])


def _backup(dest: Path) -> dict:
    from . import workbench_backup_create, workbench_backup_plan

    packable = (workbench_backup_plan.walk(
        dest, mode="full",
        trash_path=workbench_backup_create.trash_rel(dest))[0]
        if dest.is_dir() else [])
    if not packable:
        return {"ok": True, "path": "", "skipped": True}
    out = dest.parent / f"{dest.name or 'workbench'}.backups"
    try:
        made = workbench_backup_create.create(dest, out=out, mode="full")
    except OSError as exc:
        return {"ok": False, "result": result(
            "migration_restore", ok=False, code="backup_failed",
            evidence={"target": str(dest)},
            errors=[f"目标改前备份失败，未写入任何文件：{type(exc).__name__}: {exc}"])}
    if not made["ok"]:
        return {"ok": False, "result": result(
            "migration_restore", ok=False, code="backup_failed",
            evidence={"target": str(dest), "backup": made["evidence"]},
            errors=["目标改前备份未成功，未写入任何文件："] + made["errors"])}
    return {"ok": True, "path": made["evidence"]["package"], "skipped": False}


def _staged_rel(row: dict, external: list[dict]) -> str:
    if row["target_rel"] is None:
        staged = f"external-files/{len(external) + 1:04d}-{Path(row['package_rel']).name}"
        external.append({"staged_rel": staged, "target_path": row["target_path"],
                         "label": row["label"]})
        return staged
    return "files/" + row["target_rel"]


def _stage(stage: Path, manifest: dict, built: dict, pkg: Path) -> None:
    (stage / "files").mkdir(parents=True, exist_ok=True)
    external: list[dict] = []
    planned = built.get("planned") or {}
    for row in built["rows"]:
        rel = row["package_rel"]
        raw = planned.get(rel)
        if raw is None:
            raw = (Path(pkg) / rel).read_bytes()
        staged = _staged_rel(row, external)
        target = stage / staged
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    if external:
        (stage / "external-targets.json").write_text(
            json.dumps(external, ensure_ascii=False, indent=1), encoding="utf-8")


def _staged_map(stage: Path) -> dict:
    mapping: dict = {}
    path = stage / "external-targets.json"
    if path.is_file():
        for item in json.loads(path.read_text(encoding="utf-8")) or []:
            mapping[item["target_path"]] = item["staged_rel"]
    return mapping


def _reconcile(stage: Path, manifest: dict, built: dict) -> None:
    external = _staged_map(stage)
    planned = built.get("planned") or {}
    for row in built["rows"]:
        rel = row["package_rel"]
        path = (stage / external[row["target_path"]] if row["target_rel"] is None
                else stage / "files" / row["target_rel"])
        if not path.is_file():
            raise ValueError(f"{row['label']} 暂存区缺失")
        want = (deployment_preview.sha_bytes(planned[rel])
                if rel in planned else row["sha256"])
        got = sha256_file(path)
        if got != want:
            raise ValueError(f"{row['label']} 暂存后 hash 不符（{got[:19]}…）")


def _postcheck(dest: Path, manifest: dict, built: dict) -> list[str]:
    findings: list[str] = []
    planned = built.get("planned") or {}
    for row in built["rows"]:
        rel = row["package_rel"]
        final = Path(row["target_path"])
        label = row["label"]
        if not final.is_file():
            findings.append(f"{label}: 迁移后不存在")
            continue
        want = deployment_preview.sha_bytes(planned[rel]) if rel in planned \
            else row["sha256"]
        if sha256_file(final) != want:
            findings.append(f"{label}: 迁移后 hash 与计划不符")
    return findings


def _clear(marker: Path) -> None:
    try:
        marker.unlink()
    except OSError:
        pass


def capped(lines: list[str]) -> list[str]:
    if len(lines) <= ERROR_CAP:
        return lines
    return lines[:ERROR_CAP] + [f"…另有 {len(lines) - ERROR_CAP} 项"]


__all__ = ["ERROR_CAP", "MARKER_REL", "STAGE_PREFIX", "capped",
           "import_package", "start_spec"]
