"""``backup-prune``: trim old packages by total size, never automatically (#161).

Why this module exists
---------------------
``backup_create`` produced verifiable packages and nothing ever removed one
(#161's second half: five ``workbench_backup*.py`` modules, zero ``prune`` or
``retention`` hits). A backup directory that only grows is not a retention
policy; it is a disk that fills until the next backup fails, which is the one
failure a disaster-recovery path cannot afford.

The ruling this implements (Issue #161, 建议)
-------------------------------------------
按大小（``backup.max_total_gb``）＋ 手动确认（``prune_mode`` ``manual_confirm``）
＋ **先列出再删**. Auto-pruning a backup deletes the last copy of the thing the
package exists for, so nothing here deletes on a schedule, on ``backup_create``,
or on exceeding the cap: :func:`plan` only lists, and :func:`prune` deletes the
packages the operator names, oldest first, and only while the total is above the
cap.

``verify`` gating (硬判据 10)
-----------------------------
A package that fails :func:`super_agent.workbench_backup_verify.verify` is
**never** a candidate. It may already be broken — truncated, tampered, missing a
file — and deleting it removes the only record of what it held. A broken package
is the one an operator most needs to keep, examine, and decide about by hand, so
it is reported beside the candidates rather than silently omitted: "3 over the
cap but 1 unverifiable" is a different situation from "3 over the cap".

Ordering and the cap
--------------------
Candidates are ordered by ``created_at`` from the manifest, oldest first, so
"delete the oldest" is the same sentence in the listing and in the deletion.
Deletion stops as soon as the remaining total is at or below the cap: removing
one package more than necessary is a loss with no benefit.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import workbench_backup_create, workbench_backup_verify, workbench_retention
from .workbench_result import result

#: Where ``backup_create`` writes by default, relative to the workbench root.
BACKUPS_REL = "backups"


def plan(*, root) -> dict:
    """``{cap, total, candidates, keep, unverifiable}``. Reads only.

    A cap of ``None`` (nothing configured) is ``ok=True, code=no_cap`` with an
    empty candidate list: "you asked nothing to be limited" is an answer, and
    refusing would make the command unusable on every deployment that never
    opts in.
    """
    base = Path(root)
    doc, config_problem = workbench_retention.document(base)
    if config_problem:
        # ``document`` validates the sections, so a negative cap, a string or a
        # bool arrives here rather than as a listing of every package
        # (QA 7301275750 P0-1).
        return result("backup_prune", ok=False, code="config_unreadable",
                      evidence={"root": str(base)},
                      errors=[(f"{config_problem}：上限读不出或非法，无法判断哪些包可删，"
                               "拒绝列出")])
    limits = workbench_retention.backup_limits(doc)
    directory = base / BACKUPS_REL
    evidence = {"root": str(base), "backups_dir": str(directory),
                "cap_bytes": limits["max_total_bytes"],
                "max_total_gb": limits["max_total_gb"],
                "prune_mode": limits["prune_mode"],
                "total_bytes": 0, "candidates": [], "keep": [],
                "unverifiable": []}
    if limits["max_total_bytes"] is None:
        return result("backup_prune", code="no_cap", evidence=evidence,
                      warnings=["未配置 backup.max_total_gb：不设上限，列出候选为空"])
    if not directory.is_dir():
        return result("backup_prune", code="empty", evidence=evidence,
                      warnings=[f"备份目录不存在：{directory}（还没跑过 backup）"])
    rows, problems = _packages(directory)
    evidence["unverifiable"] = problems
    total = sum(int(row["bytes"]) for row in rows)
    evidence["total_bytes"] = total
    evidence["package_count"] = len(rows)
    if total <= limits["max_total_bytes"]:
        evidence["keep"] = [row["name"] for row in rows]
        return result("backup_prune", code="under_cap", evidence=evidence,
                      warnings=[f"总占用 {total} B 未超上限：无需清理"])
    over, running = [], total
    for row in rows:                      # oldest first
        if running <= limits["max_total_bytes"]:
            break
        over.append(row)
        running -= int(row["bytes"])
    evidence["candidates"] = over
    evidence["keep"] = _kept_names(rows, {row["name"] for row in over})
    return result("backup_prune", evidence=evidence,
                  warnings=[(f"总占用 {total} B 超上限 "
                             f"{limits['max_total_bytes']} B：候选 {len(over)} 个，"
                             "确认后逐个删除（不自动删）")])


def prune(*, root, names, confirm: bool = False) -> dict:
    """Delete the named packages, oldest first, until the total is under the cap.

    ``names`` is what the operator copied out of the listing. Each one is
    re-checked here against a **fresh** :func:`plan`: a package that has since
    stopped verifying, or one that is no longer above the cap, is refused rather
    than deleted, because the listing was the authorisation and this call must
    not widen it.

    An empty ``names`` is refused (nothing was authorised); the whole listing is
    not a default.
    """
    base = Path(root)
    wanted = [str(name).strip() for name in (names or []) if str(name or "").strip()]
    if not confirm:
        return result("backup_prune", ok=False, code="confirm_required",
                      evidence={"root": str(base), "names": wanted},
                      errors=[("backup-prune 必须带 --confirm：备份是灾难恢复的"
                              "最后一份，删除要人工确认")])
    if not wanted:
        return result("backup_prune", ok=False, code="package_required",
                      errors=[("backup-prune 需要 --package <名字>（可重复）："
                              "不接受「删全部」")])
    listed = plan(root=base)
    if not listed["ok"]:
        return result("backup_prune", ok=False, code=listed["code"],
                      evidence=listed["evidence"], errors=listed["errors"])
    candidates = {row["name"]: row for row in listed["evidence"]["candidates"]}
    deleted: list[dict] = []
    skipped: list[dict] = []
    directory = Path(listed["evidence"]["backups_dir"])
    for name in wanted:
        row = candidates.get(name)
        if row is None:
            skipped.append({"name": name, "reason": "not_a_candidate"})
            continue
        target = directory / name
        try:
            resolved = target.resolve()
            if resolved.parent != directory.resolve():
                skipped.append({"name": name, "reason": "outside_backups"})
                continue
            shutil.rmtree(resolved)
        except OSError as exc:
            return result("backup_prune", ok=False, code="delete_failed",
                          evidence={"root": str(base), "deleted": deleted,
                                    "skipped": skipped, "failed": name},
                          errors=[(f"{name} 删除失败（{type(exc).__name__}: {exc}）："
                                   f"已删 {len(deleted)} 个，其余未动")])
        deleted.append({"name": name, "bytes": row["bytes"],
                        "created_at": row["created_at"]})
    after = plan(root=base)
    evidence = {"root": str(base), "deleted": deleted, "skipped": skipped,
                "freed_bytes": sum(int(row["bytes"]) for row in deleted),
                "total_bytes": after["evidence"].get("total_bytes"),
                "cap_bytes": listed["evidence"].get("cap_bytes")}
    warnings = []
    if skipped:
        warnings.append(f"{len(skipped)} 个名字不是候选（未到期／不在上限内／"
                        "verify 未通过）：见 evidence.skipped，未删除")
    return result("backup_prune", evidence=evidence, warnings=warnings)


def _packages(directory: Path) -> tuple[list[dict], list[dict]]:
    """``(verified rows, unverifiable rows)``, each sorted oldest first.

    A directory is a package when it holds a ``manifest.json``; a ``.stage-``
    directory is a half-built one and is listed as unverifiable rather than
    counted, because its size is not a package the operator can restore from.
    """
    verified: list[dict] = []
    problems: list[dict] = []
    try:
        entries = sorted(path for path in directory.iterdir() if path.is_dir())
    except OSError as exc:
        return [], [{"name": directory.name,
                     "reason": f"unreadable: {type(exc).__name__}: {exc}"}]
    for path in entries:
        if not (path / workbench_backup_create.MANIFEST_NAME).is_file():
            problems.append({"name": path.name, "reason": "no_manifest"})
            continue
        out = workbench_backup_verify.verify(path)
        if not out["ok"]:
            problems.append({"name": path.name, "reason": out["code"],
                             "errors": list(out["errors"][:3])})
            continue
        size, problem = _size(path)
        if problem:
            problems.append({"name": path.name, "reason": "unmeasurable",
                             "errors": [problem]})
            continue
        verified.append({"name": path.name, "bytes": size,
                         "created_at": _manifest_stamp(path)})
    verified.sort(key=lambda row: (row["created_at"], row["name"]))
    return verified, problems


def _size(path: Path) -> tuple[int, str]:
    """``(bytes below path, "")``; the message when a file cannot be measured.

    A size that cannot be read is **not** counted as zero: the cap is what makes
    a package deletable, and an unmeasured package would look small enough to
    keep while occupying whatever it occupies.
    """
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError as exc:
            return 0, f"{item} 无法读取大小（{type(exc).__name__}: {exc}）"
    return total, ""


def _manifest_stamp(path: Path) -> str:
    """``created_at`` from the package's own manifest; ``""`` when unreadable.

    ``verify`` has already refused a package whose manifest will not parse, so a
    blank answer here is an older manifest shape rather than a broken one; the
    name is the fallback sort key and the listing prints the raw value.
    """
    try:
        doc = json.loads((path / workbench_backup_create.MANIFEST_NAME)
                         .read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"unknown: {type(exc).__name__}"
    return str(doc.get("created_at") or "")


def _kept_names(rows: list[dict], deleted: set[str]) -> list[str]:
    return [row["name"] for row in rows if row["name"] not in deleted]


__all__ = ["BACKUPS_REL", "plan", "prune"]
