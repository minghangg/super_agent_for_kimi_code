"""``archive_apply``: snapshot, copy, reconcile, index — or nothing (#81 2b-2 §7).

Why this module exists
---------------------
§7 lists the order and the four things it buys, and the order *is* the guarantee:

```text
pre-archive snapshot → copy into <target>/<archive_id>/ → hash reconcile → index
```

Each step answers one way for the next to fail safely:

* **re-scan first, then compare digests.** A plan is a token, not a promise: a
  file edited (or a pin added) between ``archive_scan`` and now must stop the
  apply (§7 "hash 变化阻止移动"), and it must stop it **before** anything is
  copied. Re-scanning is cheaper and stricter than trusting the plan's hashes.
* **snapshot before the copy.** §7 lists 备份 first. It goes to
  ``<root>.backups/archive-<archive_id>/`` — beside the root, not inside it,
  because a snapshot left inside would be a new directory that was not there
  before, and deleting the root (when a backup is worth most) would take it along
  — as a 2a-format package, so an archive that later turns out to have copied the
  wrong bytes has a verifiable record of what was planned. It is a copy of the
  *planned* files, not of the whole workbench: an archive of one directory must
  not snapshot the deployment.
* **copy, never move.** §7's "移动/复制" and its closing rule ("自动删除不在本单
  开放，清理永远另走清单和授权") pull in opposite directions the moment a move is
  chosen, because a move deletes the source. Copying keeps the source byte for
  byte, which is also why 硬判据 4 ("归档失败保留原文件") holds by construction
  rather than by a rollback path.
* **no delete call in this file.** There is no ``unlink``, ``rmtree`` or
  ``os.remove`` here at all — not even for a failed run's partial output. A
  failure leaves the partial batch directory in place, names it in the result,
  and writes no index entry, so the next run picks a new ``archive_id`` and the
  operator cleans up through the separate listing-and-authorisation path §7
  requires. That is a deliberate cost (some garbage on failure) bought with the
  property "this operation cannot destroy a file", tested by grepping this
  module's source for the three delete spellings.
* **index last.** The index is what makes a batch findable; written before the
  bytes are proven, it would advertise an archive that is not there.

Target layout: ``<target>/<archive_id>/manifest.json`` beside
``<target>/<archive_id>/files/<rel>`` — the same two names 2a's packages use, so
a reader who has seen one knows where the hashes live in the other.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from . import workbench_archive_index, workbench_archive_scan
from .workbench_backup_create import FORMAT_VERSION, MANIFEST_NAME, PAYLOAD_DIR
from .workbench_backup_paths import escape_reason, normalize
from .workbench_result import result

#: Where the pre-archive snapshot goes, beside the root — the same reasoning
#: 2b-1's ``migration_apply`` uses: a snapshot inside the root would be a new
#: directory that was not there before, so "unchanged" stops being true.
SNAPSHOT_PREFIX = "archive-"

#: How many findings ``errors`` carries before it says "and N more".
ERROR_CAP = 20


def apply(plan) -> dict:
    """Archive what ``plan`` lists, or leave every source byte alone.

    Accepts the whole result ``archive_scan`` returned (what a script has after
    one command) or the plan dict itself (an in-process caller). Both resolve to
    the plan here so the writer never guesses which shape it was handed.
    """
    if isinstance(plan, dict) and isinstance(plan.get("plan"), dict):
        plan = plan["plan"]
    if not isinstance(plan, dict) or not plan.get("kind") or not plan.get("source"):
        return result("archive_apply", ok=False, code="plan_required",
                      errors=[("archive_apply 要的是 archive_scan 返回的计划"
                               "（含 kind/source/target），不接受手工拼的计划")])
    kind = str(plan["kind"])
    root = Path(str(plan.get("root") or ""))
    source = Path(str(plan["source"]))
    if not root.is_dir():
        return result("archive_apply", ok=False, code="root_missing",
                      evidence={"root": str(root)},
                      errors=[f"工作台根不存在或不是目录：{root}"])
    from . import workbench_retention

    # Checked **before** the copy (QA 7301275750 P0-2): a bad
    # ``retention.evidence`` used to be caught only after the snapshot and the
    # batch were on disk, and ``days: 0`` used to pass and be written into the
    # index, so the batch was expired the next second.
    doc, config_problem = workbench_retention.document(root)
    if config_problem:
        return result("archive_apply", ok=False, code="config_unreadable",
                      evidence={"root": str(root)},
                      errors=[f"{config_problem}：保留策略非法，未归档任何文件"])
    fresh = workbench_archive_scan.scan(kind, root=root, source=source)
    if not fresh["ok"]:
        return result("archive_apply", ok=False, code="rescan_failed",
                      evidence={"rescan": fresh["evidence"]},
                      errors=["复核未通过，未写入任何文件："] + fresh["errors"])
    current = fresh.get("plan")
    if current is None or current.get("digest") != plan.get("digest"):
        return result("archive_apply", ok=False, code="plan_stale",
                      evidence={"expected": plan.get("digest"),
                                "actual": (current or {}).get("digest"),
                                "blocked": (current or {}).get("blocked") or []},
                      errors=[("扫描后文件或归属已变（hash／pin／活动 Assignment），"
                               "未归档任何文件；重新跑 archive-scan")])
    files = current["files"]
    if not files:
        return result("archive_apply", ok=False, code="nothing_to_archive",
                      evidence={"kind": kind, "source": str(source)},
                      errors=[f"{source} 没有可归档的文件"])

    target = Path(str(current["target"]))
    archive_id = _archive_id()
    batch = target / archive_id
    if batch.exists():
        return result("archive_apply", ok=False, code="archive_exists",
                      evidence={"batch": str(batch)},
                      errors=[f"{batch} 已存在：归档批次不覆盖已有目录"])

    snapshot = _snapshot(root, archive_id, files, source,
                        current.get("blocked") or [])
    if not snapshot["ok"]:
        return snapshot["result"]
    copied, problem = _copy_into(batch, source, files)
    if problem:
        return result("archive_apply", ok=False, code=problem[0],
                      evidence={"batch": str(batch), "snapshot": snapshot["path"],
                                "copied": copied},
                      errors=[problem[1]])
    residual = _reconcile(batch, files)
    if residual:
        return result("archive_apply", ok=False, code="reconcile_failed",
                      evidence={"batch": str(batch), "snapshot": snapshot["path"],
                                "residual": residual, "partial": True},
                      errors=_cap(["归档后对账：" + line for line in residual]))
    created_at = workbench_archive_index.stamp(time.time())
    row = workbench_archive_index.entry(
        archive_id=archive_id, kind=kind, source=str(source),
        target=str(batch), files=len(files),
        total_bytes=sum(int(row["bytes"]) for row in files),
        sha256=_batch_digest(files), created_at=created_at,
        retention=workbench_archive_index.retention_for(
            kind, plan.get("policy"), doc=doc),
        manifest=str(batch / MANIFEST_NAME))
    try:
        workbench_archive_index.write_manifest(row, files, batch=batch,
                                              blocked=current.get("blocked") or [])
    except OSError as exc:
        return result("archive_apply", ok=False, code="manifest_failed",
                      evidence={"batch": str(batch), "snapshot": snapshot["path"]},
                      errors=[(f"批次清单未写入（{type(exc).__name__}: {exc}）："
                               "索引未写，批次内容在盘上但无法对账")])
    try:
        index = workbench_archive_index.append(root, row)
    except (OSError, ValueError) as exc:
        return result("archive_apply", ok=False, code="index_failed",
                      evidence={"batch": str(batch), "snapshot": snapshot["path"],
                                "entry": row},
                      errors=[(f"批次已落盘但索引未写入（{type(exc).__name__}: {exc}）："
                               "批次内容完整，索引可依 manifest 重建")])
    evidence = {"kind": kind, "archive_id": archive_id, "batch": str(batch),
                "snapshot": snapshot["path"], "files": len(files),
                "bytes": row["bytes"], "sha256": row["sha256"],
                "created": len(copied), "blocked": len(current.get("blocked") or []),
                "index": str(index), "retention": row["retention"],
                "source_retained": True}
    return result("archive_apply", evidence=evidence,
                  warnings=[(f"源文件保留未删（{source}）：本单不含任何删除路径，"
                             "清理另走清单与授权")])


def _archive_id() -> str:
    """``arch-<utc stamp>-<random>``: sortable by time, unique per run."""
    from .workbench_result import new_id

    return "arch-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + new_id()


def _snapshot(root: Path, archive_id: str, files: list[dict], source: Path,
              blocked: list[dict]) -> dict:
    """Copy the planned files into a 2a-format package beside the root.

    Refuses to start a copy when the package cannot be written: §7 puts 备份
    first, so "no snapshot" must mean "no archive", not "archive anyway".
    """
    out = root.parent / f"{root.name or 'workbench'}.backups" / (SNAPSHOT_PREFIX + archive_id)
    stage = out.parent / (".stage-" + out.name)
    payload = stage / PAYLOAD_DIR
    try:
        payload.mkdir(parents=True, exist_ok=True)
        entries = []
        for row in files:
            rel = normalize(row["path"])
            dest = payload / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / rel, dest)
            entries.append({"path": rel, "bytes": dest.stat().st_size,
                            "sha256": workbench_archive_scan.sha256_file(dest)})
        manifest = {"format_version": FORMAT_VERSION,
                    "operation_id": archive_id,
                    "created_at": workbench_archive_index.stamp(time.time()),
                    "workbench": {"root": str(root), "schema_version": None},
                    "mode": "archive",
                    "source": {"kind": "archive", "from": str(source)},
                    "contains_credentials": False,
                    "counts": {"files": len(entries),
                               "bytes": sum(int(e["bytes"]) for e in entries),
                               "directories": 0},
                    "files": entries, "directories": [],
                    # The scan's blocked files are what the snapshot leaves out,
                    # and 2a's manifest shape has a place to say so.
                    "excluded": [{"path": row["path"], "reason": row["reason"]}
                                 for row in blocked]}
        (stage / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8")
        os.replace(stage, out)
    except OSError as exc:
        return {"ok": False, "result": result(
            "archive_apply", ok=False, code="snapshot_failed",
            evidence={"snapshot": str(stage)},
            errors=[(f"预归档快照失败，未归档任何文件（{type(exc).__name__}: {exc}）："
                     "常见原因是 backups 目录不可写")])}
    return {"ok": True, "path": str(out)}


def _copy_into(batch: Path, source: Path, files: list[dict]):
    """Copy every planned file into ``batch/files``; ``(copied, problem)``.

    ``problem`` is ``(code, message)`` for the first failure. Nothing is removed
    on failure: the partial directory stays, is named in the result, and gets no
    index entry.
    """
    payload = batch / PAYLOAD_DIR
    copied: list[str] = []
    try:
        payload.mkdir(parents=True, exist_ok=True)
        for row in files:
            rel = normalize(row["path"])
            reason = escape_reason(rel)
            if reason:
                # The scan refused these already; reaching one means the plan was
                # edited in transit, which is exactly when to stop.
                return copied, ("path_escape", f"计划里的路径 {rel} {reason}：拒绝归档")
            dest = payload / rel
            if dest.exists():
                return copied, ("target_exists",
                                f"{dest} 已存在：批次目录不覆盖已有文件")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / rel, dest)
            copied.append(rel)
    except OSError as exc:
        return copied, ("copy_failed",
                        (f"复制失败（{type(exc).__name__}: {exc}）："
                         f"目标可能不可写。源文件未改动，已复制 {len(copied)} 个文件"))
    return copied, None


def _reconcile(batch: Path, files: list[dict]) -> list[str]:
    """Every copied file against the plan's hash and size (§7 对账)."""
    findings: list[str] = []
    payload = batch / PAYLOAD_DIR
    for row in files:
        rel = normalize(row["path"])
        here = payload / rel
        if not here.is_file():
            findings.append(f"{rel}: 归档后不存在")
            continue
        got = workbench_archive_scan.sha256_file(here)
        if got != str(row.get("sha256") or ""):
            findings.append(f"{rel}: hash 与扫描时不符（{got[:19]}…）")
            continue
        size = row.get("bytes")
        if isinstance(size, int) and here.stat().st_size != size:
            findings.append(f"{rel}: 字节数不符（计划 {size}，实际 {here.stat().st_size}）")
    return findings


def _batch_digest(files: list[dict]) -> str:
    """One digest over ``rel + hash`` lines: the batch's identity in the index."""
    import hashlib

    lines = sorted(f"{normalize(row['path'])}:{row['sha256']}" for row in files)
    raw = "\n".join(lines).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _cap(lines: list[str]) -> list[str]:
    if len(lines) <= ERROR_CAP:
        return lines
    return lines[:ERROR_CAP] + [f"…另有 {len(lines) - ERROR_CAP} 项，见 evidence.residual"]


__all__ = ["ERROR_CAP", "SNAPSHOT_PREFIX", "apply"]
