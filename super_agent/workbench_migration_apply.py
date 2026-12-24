"""``migration_apply``: import a previewed plan into a root, or leave it untouched (§6, 2b-1).

Why this module exists
---------------------
This is the half of migration that writes. §6's flow is an ordered sequence with
exactly one rollback point, and the order *is* the safety property:

```text
verify → pre-import backup → .migrating marker → write staging
→ hash reconciliation → move into place → clear marker
```

Each step answers one way for the next to fail safely:

* **verify again, first.** A plan is a token, not a promise: the package may have
  changed between ``migration_preview`` and now, and importing bytes nobody
  verified is the one outcome §6 calls unacceptable. The plan's digest is
  recomputed too, so a plan built for another target cannot be replayed here.
* **backup before any write**, and **outside the target root**. The target may be
  non-empty (all byte-identical, else preview would have refused); its current
  bytes are the only thing a rollback can restore, so they are packaged first, by
  2a's own writer. Outside the root because a snapshot left inside it is a new
  directory that was not there before — "restored to its previous state" would
  then be an approximation, and deleting the target (the case a backup is worth
  most) would take the backup with it.
* **marker before any payload.** ``data/.migrating`` is the marker
  :func:`super_agent.store.check_migration` already refuses to start on. Writing it
  first means a torn import cannot be mistaken for a finished workbench by the next
  engine start — the failure is loud instead of silent, which is the whole reason
  that marker exists.
* **staging, not in-place.** Payload and rewritten documents are written under a
  ``.stage-`` directory, hashed there, and only then moved in. A crash mid-write
  leaves a stage directory, not a half-imported root.
* **reconcile before moving.** Every staged file is re-hashed and compared to what
  the plan says. A mismatch here is a bug in *this* code, and it is caught while
  the target is still untouched.
* **rollback deletes only what appeared.** ``created`` is appended to **as each
  path is created**, so an ``OSError`` halfway through leaves an exact list. Files
  that were already in the target are never in it — they were not ours to remove,
  and removing them would be a second way to lose the operator's data.
* **the source is never deleted.** §6: "迁移成功后旧目录保留". Nothing in this
  module takes a source path at all; the package is a copy.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import (
    workbench_backup_create,
    workbench_maintenance,

    workbench_backup_plan,
    workbench_migration_commit,
    workbench_migration_plan,
    workbench_migration_stage,
)
from .store import MIGRATION_MARKER
from .workbench_backup_create import MANIFEST_NAME, sha256_file
from .workbench_backup_paths import normalize
from .workbench_result import result

#: The marker's location inside a root: ``data/`` is the runtime root the engine
#: refuses to start under, so the marker goes where that check looks.
MARKER_REL = ("data", MIGRATION_MARKER)

#: How many findings ``errors`` carries before it says "and N more". A rollback
#: that lists 400 files buries the first one, which is the one to fix.
ERROR_CAP = 20


def apply(plan) -> dict:
    """Import a previewed plan while holding the target locks (V4 §6.6)."""
    if not isinstance(plan, dict) or not plan.get("package") or not plan.get("target"):
        return _apply(plan)
    target = str(plan["target"])
    job_id = str(plan.get("job_id") or plan.get("operation_id")
                 or plan.get("digest") or "")
    try:
        with workbench_maintenance.target_locks(
                target, job_id=job_id, purpose="migration") as normalized:
            plan = {**plan, "target": str(normalized)}
            return _apply(plan)
    except ValueError as exc:
        return result("migration_apply", ok=False, code="target_unusable",
                      evidence={"target": target}, errors=[str(exc)])
    except workbench_maintenance.LockBusy as exc:
        return result("migration_apply", ok=False, code="maintenance_busy",
                      evidence={"target": target}, errors=[str(exc)])


def _apply(plan) -> dict:
    """Import the plan ``migration_preview`` produced. Returns the one shape.

    ``plan`` carries the rewritten documents, so what is written is exactly what
    was previewed. It is re-verified rather than trusted: the digest says what the
    preview saw, and the re-preview says whether that is still true.
    """
    if not isinstance(plan, dict) or not plan.get("package") or not plan.get("target"):
        return result("migration_apply", ok=False, code="plan_required",
                      errors=["migration_apply 需要 migration_preview 给出的计划"])
    pkg = Path(str(plan["package"]))
    dest = Path(str(plan["target"]))
    fresh = workbench_migration_plan.preview(
        pkg, dest, remaps=plan.get("remaps") or None)
    if not fresh["ok"]:
        return result("migration_apply", ok=False, code="plan_stale",
                      evidence={"package": str(pkg), "target": str(dest),
                                "repreview": fresh["evidence"]},
                      errors=["复核未通过，未写入任何文件："] + fresh["errors"])
    if fresh["evidence"]["plan"] != plan.get("digest", plan.get("plan")):
        return result("migration_apply", ok=False, code="plan_stale",
                      evidence={"expected": plan.get("digest", plan.get("plan")),
                                "actual": fresh["evidence"]["plan"]},
                      errors=["计划与当前包/目标不一致（包或目标已变），重新跑 preview"])

    manifest = _manifest(pkg)
    backup = _pre_import_backup(dest)
    if not backup["ok"]:
        return backup["result"]
    revised = fresh["plan"]["documents"]
    created: list[str] = []
    marker = dest.joinpath(*MARKER_REL)
    stage = dest.parent / f"{workbench_migration_commit.STAGE_PREFIX}{os.getpid()}"
    try:
        workbench_migration_stage.write(stage, pkg, manifest, revised)
        workbench_migration_stage.reconcile(stage, manifest, revised)
    except (OSError, ValueError) as exc:
        shutil.rmtree(stage, ignore_errors=True)
        return result("migration_apply", ok=False, code="stage_failed",
                      evidence={"package": str(pkg), "target": str(dest),
                                "stage": str(stage), "backup": backup["path"]},
                      errors=[f"写暂存区失败，目标未改动：{type(exc).__name__}: {exc}"])
    try:
        workbench_migration_commit.ensure_dir(marker.parent, created)
        marker.write_text(json.dumps({"source": str(pkg), "target": str(dest)},
                                     ensure_ascii=False), encoding="utf-8")
        # Recorded as ours so a rollback removes it **in order**: the marker lives
        # in ``data/``, and ``data/`` cannot be removed while the marker is inside
        # it. Clearing the marker after the cleanup instead left an empty ``data/``
        # behind — measured: the target root survived the rollback and was no longer
        # "the state before the migration".
        created.append(str(marker))
        moved, skipped = workbench_migration_commit.move_in(stage, dest, created)
    except OSError as exc:
        shutil.rmtree(stage, ignore_errors=True)
        removed = workbench_migration_commit.cleanup(dest, created)
        _clear_marker(marker)
        return result("migration_apply", ok=False, code="import_failed",
                      evidence={"package": str(pkg), "target": str(dest),
                                "backup": backup["path"], "rolled_back": removed,
                                "error_class": type(exc).__name__},
                      errors=[(f"导入失败，已回滚（删除本次新建的 {len(removed)} 项）："
                               f"{type(exc).__name__}: {exc}")])
    shutil.rmtree(stage, ignore_errors=True)
    _clear_marker(marker)
    residual = _residual(dest, manifest, revised)
    evidence = {
        "package": str(pkg), "target": str(dest),
        "moved": moved, "skipped": skipped,
        "directories": len(manifest.get("directories") or []),
        "backup": backup["path"], "backup_skipped": backup["skipped"],
        "rewritten": fresh["plan"]["config_changes"], "residual": residual,
        "created": len(created),
    }
    if residual:
        return result("migration_apply", ok=False, code="residual_paths",
                      evidence=evidence,
                      errors=_cap([f"迁移后复核：{line}" for line in residual]))
    return result("migration_apply", evidence=evidence)


def _pre_import_backup(dest: Path) -> dict:
    """Snapshot the target's current bytes **outside** it; refuse to continue on failure.

    §6's second step, with the one judgement call this module makes about it: a
    target that does not exist, or exists and holds no packable file, has nothing
    to snapshot, so the step is recorded as ``skipped`` rather than faked. An
    empty directory the backup writer would refuse ("这不是一个装好的工作台") is
    not a failure to roll back over — there is no byte to lose, and producing a
    package of nothing would put a backup in the operator's history that restores
    to nothing.

    A non-empty target that previewed clean holds files byte-identical to the
    package, so this snapshot is not a copy of *different* data — it is the record
    a rollback is checked against, and skipping it because "the files are the same
    anyway" would remove the only evidence of what the root looked like before.
    """
    packable = (workbench_backup_plan.walk(dest, mode="full",
                                           trash_path=workbench_backup_create.trash_rel(dest))[0]
                if dest.is_dir() else [])
    if not packable:
        return {"ok": True, "path": "", "skipped": True}
    out = dest.parent / f"{dest.name or 'workbench'}.backups"
    try:
        made = workbench_backup_create.create(dest, out=out, mode="full")
    except OSError as exc:
        return {"ok": False, "result": result(
            "migration_apply", ok=False, code="backup_failed",
            evidence={"target": str(dest)},
            errors=[f"预导入备份失败，未写入任何文件：{type(exc).__name__}: {exc}"])}
    if not made["ok"]:
        return {"ok": False, "result": result(
            "migration_apply", ok=False, code="backup_failed",
            evidence={"target": str(dest), "backup": made["evidence"]},
            errors=["预导入备份未成功，未写入任何文件："] + made["errors"])}
    return {"ok": True, "path": made["evidence"]["package"], "skipped": False}


def _clear_marker(marker: Path) -> None:
    """Best effort by design, and the reason is in ``store.check_migration``."""
    try:
        marker.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        # A marker that outlives a clean finish refuses the next engine start with
        # the path in the message; killing the successful migration over it would be
        # worse, and the operator can delete one file.
        pass


def _residual(dest: Path, manifest: dict, revised: dict) -> list[str]:
    """Old paths still visible under ``dest`` after the move (§6 criterion 3).

    Two directions: the rewritten documents are scanned for the source root as a
    **string** (the operator's grep, not a key filter), and every packaged file is
    re-hashed — a file that did not arrive is a migration that lost data while
    reporting success.
    """
    findings: list[str] = []
    root = str(((manifest.get("workbench") or {}).get("root")) or "").strip()
    from . import workbench_migration_paths as paths

    if root:
        for rel in sorted(revised or {}):
            findings.extend(f"{rel}: {key} 仍含源根 {root}"
                            for key in paths.residual_hits(revised[rel], root))
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel:
            continue
        final = dest / rel
        if not final.is_file():
            findings.append(f"{rel}: 迁移后不存在")
        elif rel not in (revised or {}) and sha256_file(final) != str(
                row.get("sha256") or ""):
            findings.append(f"{rel}: 迁移后 hash 与清单不符")
    return findings


def _manifest(pkg: Path) -> dict:
    return json.loads((pkg / MANIFEST_NAME).read_text(encoding="utf-8"))


def _cap(lines: list[str]) -> list[str]:
    if len(lines) <= ERROR_CAP:
        return lines
    return lines[:ERROR_CAP] + [f"…另有 {len(lines) - ERROR_CAP} 项，见 evidence.residual"]


__all__ = ["ERROR_CAP", "MARKER_REL", "_apply", "apply"]
