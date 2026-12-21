"""The write half of ``restore``: back up, stage, reconcile, move, roll back (P2-3).

Why this module exists
----------------------
:mod:`super_agent.migration` owns the command and its order; this module owns
the part of that order that touches the target. The seam is the one the order
already draws: everything up to and including the preview *reads*, everything
from the backup on *writes*, and keeping both in one file made the command
answer "should I" and "undo it" at once.

The steps, and why each is where it is
--------------------------------------
* **back up first, outside the target.** The target's current bytes are the only
  thing a rollback can be checked against, and a snapshot left inside it would be
  a new directory that was not there before.
* **stage, then reconcile.** Payload and rewritten documents are assembled under
  ``.stage-restore-<pid>`` and every hash is re-read there; a mismatch is caught
  while the target is still untouched.
* **marker before any payload.** ``data/.migrating`` is what
  ``store.check_migration`` already refuses to start on, so a torn import is loud
  rather than mistaken for a finished workbench.
* **roll back by deleting what this run created**, recorded as each path is made.
  A file that was already in the target is never in that list: it was not ours to
  remove.
* **postcheck after the move.** Every member present, every byte as planned. A
  file that did not arrive is a migration that lost data while reporting success.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import deployment_manifest, deployment_preview
from . import workbench_migration_commit as commit
from .store import MIGRATION_MARKER
from .workbench_backup_create import sha256_file
from .workbench_backup_paths import normalize
from .workbench_result import result

#: The marker's location inside a root: ``data/`` is where ``store`` looks.
MARKER_REL = ("data", MIGRATION_MARKER)

#: The staging prefix; a directory left by a crash is recognisable by it.
STAGE_PREFIX = ".stage-restore-"

#: How many findings an error list carries before it says "and N more".
ERROR_CAP = 20


def import_package(pkg: Path, dest: Path, shown: dict, *, remaps=None,
                   session_root: str = "", move_in=None,
                   reconcile=None) -> dict:
    """Run the whole write phase for an already-previewed import.

    ``shown`` is the preview evidence the result carries back, so the operator's
    answer about what changed travels with the outcome instead of being rebuilt.
    ``move_in``/``reconcile`` are the two steps whose failure is the interesting
    case, and they are injectable so a caller can substitute them (the tests
    simulate a disk failure there); omitted, the real implementations run.
    Every failure returns a result; none raises.
    """
    move_in = move_in or commit.move_in
    reconcile = reconcile or _reconcile
    backup = _backup(dest)
    if not backup["ok"]:
        return backup["result"]
    manifest = deployment_manifest.read(pkg)
    plan = deployment_preview.planned_bytes(pkg, dest, remaps=remaps,
                                            session_root=session_root)
    stage = dest.parent / f"{STAGE_PREFIX}{os.getpid()}"
    created: list[str] = []
    marker = dest.joinpath(*MARKER_REL)
    failed = _assemble(stage, manifest, plan, pkg, shown, backup["path"],
                       reconcile)
    if failed is not None:
        return failed
    try:
        moved, skipped = _place(stage, dest, marker, created, pkg, move_in)
    except OSError as exc:
        return _rollback(stage, dest, marker, created, shown, backup["path"], exc)
    shutil.rmtree(stage, ignore_errors=True)
    _clear(marker)
    return _finish(dest, manifest, plan, shown, backup, moved, skipped)


def _finish(dest: Path, manifest: dict, plan: dict, shown: dict, backup: dict,
            moved: int, skipped: list[str]) -> dict:
    """The postcheck and the result: every member present, every byte as planned."""
    findings = _postcheck(dest, manifest, plan)
    evidence = {**shown, "moved": moved, "skipped": skipped,
                "backup": backup["path"], "backup_skipped": backup["skipped"],
                "postcheck": findings, "start_command": _start_command(dest)}
    if findings:
        return result("migration_restore", ok=False, code="postcheck_failed",
                      evidence=evidence,
                      errors=capped([f"迁移后复核：{line}" for line in findings]))
    return result("migration_restore", evidence=evidence,
                  warnings=[f"旧目录未删除：{shown.get('package')} 是副本"])


def _assemble(stage: Path, manifest: dict, plan: dict, pkg: Path,
              shown: dict, backup_path: str, reconcile):
    """Stage and reconcile; ``None`` on success, a ``stage_failed`` result otherwise."""
    try:
        _stage(stage, manifest, plan, pkg)
        reconcile(stage, manifest, plan)
    except (OSError, ValueError) as exc:
        shutil.rmtree(stage, ignore_errors=True)
        return result("migration_restore", ok=False, code="stage_failed",
                      evidence={**shown, "backup": backup_path},
                      errors=[f"写暂存区失败，目标未改动：{type(exc).__name__}: {exc}"])
    return None


def _place(stage: Path, dest: Path, marker: Path, created: list[str],
           pkg: Path, move_in) -> tuple[int, list[str]]:
    """Write the marker, then move the staged bytes in, recording each path."""
    commit.ensure_dir(marker.parent, created)
    marker.write_text(json.dumps({"package": str(pkg), "target": str(dest)},
                                 ensure_ascii=False), encoding="utf-8")
    created.append(str(marker))
    return move_in(stage, dest, created)


def _rollback(stage: Path, dest: Path, marker: Path, created: list[str],
              shown: dict, backup_path: str, exc: OSError) -> dict:
    """Delete exactly what this run created; the target keeps its own files."""
    shutil.rmtree(stage, ignore_errors=True)
    removed = commit.cleanup(dest, created)
    _clear(marker)
    return result("migration_restore", ok=False, code="import_failed",
                  evidence={**shown, "backup": backup_path,
                            "rolled_back": removed},
                  errors=[(f"导入失败，已回滚（删除本次新建的 {len(removed)} 项）："
                           f"{type(exc).__name__}: {exc}")])


def _backup(dest: Path) -> dict:
    """Snapshot the target **outside** it before the first byte is written.

    A target with nothing packable has nothing to lose, so the step is recorded
    as skipped rather than faked; a non-empty one is packaged by the backup
    writer so a rollback has something to be checked against.
    """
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


def _stage(stage: Path, manifest: dict, plan: dict, pkg: Path) -> None:
    """Assemble the payload under ``stage/files``: copies, then rewritten docs.

    The target-relative name is what a member lands as -- P2-1's ``control/``
    prefix is a package layout, not a directory in the target -- so the same path
    is used here, in the reconcile and by the move-in.
    """
    payload = stage / "files"
    payload.mkdir(parents=True, exist_ok=True)
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel:
            continue
        target = payload / deployment_preview.target_rel(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pkg / rel, target)
    for rel, raw in plan.items():
        path = payload / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def _reconcile(stage: Path, manifest: dict, plan: dict) -> None:
    """Every staged file against what the plan says, before anything moves.

    A rewritten document must be the bytes just written; an untouched one must
    still hash to the manifest's digest. Checking the first against the manifest
    would fail every import that changed a path, and skipping the second would
    let a copy error through.
    """
    payload = stage / "files"
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel:
            continue
        name = deployment_preview.target_rel(rel)
        path = payload / name
        if not path.is_file():
            raise ValueError(f"{name} 暂存区缺失")
        want = (deployment_preview.sha_bytes(plan[name]) if name in plan
                else str(row.get("sha256") or ""))
        got = sha256_file(path)
        if got != want:
            raise ValueError(f"{name} 暂存后 hash 不符（{got[:19]}…）")


def _postcheck(dest: Path, manifest: dict, plan: dict) -> list[str]:
    """What must hold after the move: every member present, every byte as planned."""
    findings: list[str] = []
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel:
            continue
        name = deployment_preview.target_rel(rel)
        final = dest / name
        if not final.is_file():
            findings.append(f"{name}: 迁移后不存在")
            continue
        want = (deployment_preview.sha_bytes(plan[name]) if name in plan
                else str(row.get("sha256") or ""))
        if sha256_file(final) != want:
            findings.append(f"{name}: 迁移后 hash 与计划不符")
    return findings


def _start_command(dest: Path) -> str:
    """The command that starts this deployment, **printed and not run**."""
    return f"super_agent --root {dest} run"


def _clear(marker: Path) -> None:
    """Best effort: ``store.check_migration`` already refuses to start on it."""
    try:
        marker.unlink()
    except OSError:
        pass


def capped(lines: list[str]) -> list[str]:
    """An error list cut to :data:`ERROR_CAP`, saying how many were left out."""
    if len(lines) <= ERROR_CAP:
        return lines
    return lines[:ERROR_CAP] + [f"…另有 {len(lines) - ERROR_CAP} 项"]


__all__ = ["ERROR_CAP", "MARKER_REL", "STAGE_PREFIX", "capped",
           "import_package"]
