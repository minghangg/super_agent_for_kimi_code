"""``archive-prune``: list expired batches, delete one after a confirmation (#161).

Why this module exists
---------------------
#81 recorded a retention on every batch and said nothing consumed it. This is
the consumer, and it is deliberately **not** :mod:`workbench_archive_apply`:
that module's docstring and 硬判据 6 both assert it holds no delete call, which
is a property worth keeping — an archive operation that can never destroy a file
cannot destroy one by accident. A separate module keeps that assertion true and
puts the one destructive operation where a reviewer looks for it.

Two calls, two permissions
--------------------------
* :func:`scan` is **read-only** (硬判据 1). It reads the index, resolves each
  batch's window, and returns candidates with size and path. It touches no file
  and writes no index: an operator planning a cleanup must be able to look
  without changing the tree's ``(mtime_ns, size)`` for any entry.
* :func:`prune` is destructive and takes **one** ``archive_id``. There is no
  ``--all`` on purpose (硬判据 3, same discipline as #151's "apply 必须带
  confirm"): a single command that deletes every expired batch turns one typo
  into the loss of an audit history, and the operator cannot see what it took.

The order inside :func:`prune` is the guarantee: **mark, then remove**
(硬判据 4). The ``deleted_at`` stamp goes into the index first, so a crash in the
middle leaves a batch that says "deleted" with its bytes still on disk — a state
a person can finish by hand — rather than bytes that vanished with no record.

``pinned`` is never a candidate (硬判据 2). The check is not "policy != pinned"
alone: a window of ``None`` also means "keep forever", and a batch recorded
under an unconfigured policy must not fall through to a default that deletes it.

Which directory may be removed
------------------------------
The index entry's ``target`` is a path this module will ``rmtree``, so it is
validated before use rather than trusted: it must resolve **inside**
``<root>/archive/``. An index is a file an operator can edit, and "delete
whatever directory this row names" is how a typo removes a workbench (#81's
path rule, reused through :func:`super_agent.workbench_trash.inside`).
"""
from __future__ import annotations

import calendar
import json
import shutil
import time
from pathlib import Path

from . import workbench_archive_index, workbench_retention, workbench_trash
from .workbench_result import result

#: Where every batch must live, relative to the workbench root. ``issues`` and
#: ``artifacts`` are both below ``archive/``; the guard is about the prefix, not
#: about which of the two.
ARCHIVE_REL = "archive"

#: Days per second, for turning a window into an expiry instant.
DAY_S = 86400


def scan(*, root, now=None) -> dict:
    """List expired, non-pinned batches with size and path. Reads only.

    ``now`` is injectable so a test can put a batch on either side of its window
    without waiting: the window is measured against the batch's own
    ``created_at``, and a scan that reads the wall clock only through an argument
    is the one that can be tested at all.
    """
    base = Path(root)
    doc, config_problem = workbench_retention.document(base)
    if config_problem:
        return result("archive_scan_expired", ok=False, code="config_unreadable",
                      evidence={"root": str(base)},
                      errors=[(f"{config_problem}：读不出保留期限就无法判断哪些批次到期，"
                               "拒绝列出")])
    index, problem = workbench_archive_index.load(base)
    if problem:
        return result("archive_scan_expired", ok=False, code="index_unreadable",
                      evidence={"index": str(workbench_archive_index.index_path(base))},
                      errors=[problem])
    instant = float(now if now is not None else time.time())
    candidates: list[dict] = []
    skipped: list[dict] = []
    for row in index.get("batches") or []:
        if not isinstance(row, dict):
            continue
        if row.get("deleted_at"):
            # Already pruned (QA 7301275750 P1). Without this, a deleted batch
            # stayed in the listing forever and a second ``--confirm`` rewrote
            # its ``deleted_at`` — the stamp would be "when it was last deleted",
            # which is not a fact about anything.
            skipped.append({"archive_id": row.get("archive_id"),
                            "reason": "deleted"})
            continue
        row = _sized(row)
        expiry = expiry_of(row, doc=doc, now=instant)
        if expiry["state"] != "expired":
            skipped.append({"archive_id": row.get("archive_id"),
                            "reason": expiry["state"]})
            continue
        candidate = {**expiry, "archive_id": row.get("archive_id"),
                     "kind": row.get("kind"), "target": row.get("target"),
                     "files": row.get("files"), "bytes": row.get("bytes")}
        if row.get("size_problem"):
            candidate["size_problem"] = row["size_problem"]
        candidates.append(candidate)
    candidates.sort(key=lambda row: str(row.get("expired_at") or ""))
    unknown = [row for row in candidates if row.get("size_problem")]
    evidence = {"root": str(base), "now": workbench_archive_index.stamp(instant),
                "limits": workbench_retention.table(doc),
                "candidates": candidates, "count": len(candidates),
                "bytes": sum(row["bytes"] for row in candidates
                             if isinstance(row.get("bytes"), int)),
                **({"skipped": len(skipped)} if skipped else {}),
                **({"size_unknown": unknown} if unknown else {})}
    out = result("archive_scan_expired", code="ok" if candidates else "empty",
                 evidence=evidence)
    warnings = []
    if not candidates:
        warnings.append("没有到期且可删的归档批次")
    if unknown:
        # Reported, not refused: the batch is still expired and still deletable —
        # an operator who knows its size can act, and one who does not can look.
        warnings.append(f"{len(unknown)} 个批次的大小读不出（见 evidence.size_unknown）："
                        "合计字节数不含它们")
    if warnings:
        out["warnings"] = warnings
    return out


def expiry_of(row: dict, *, doc: dict, now: float) -> dict:
    """``{state, days, source, expired_at}`` for one batch.

    ``state`` is one of ``pinned``, ``kept`` (window not reached) or ``expired``.
    ``pinned`` is checked before the numbers so a pin wins over any window,
    including one the document configures down to a day.
    """
    policy = workbench_retention.policy_of(row)
    days, source = workbench_retention.days_for(row, doc=doc)
    created = _created_ts(row.get("created_at"))
    if policy == "pinned" or days is None:
        return {"state": "pinned", "policy": policy, "days": days,
                "source": source, "expired_at": ""}
    if created is None:
        # An unreadable ``created_at`` is not "expired since forever": this
        # module deletes, and a guess here is a guess about deleting.
        return {"state": "kept", "policy": policy, "days": days,
                "source": source, "expired_at": ""}
    expired_at = created + int(days) * DAY_S
    return {"state": "expired" if expired_at <= now else "kept",
            "policy": policy, "days": days, "source": source,
            "expired_at": workbench_archive_index.stamp(expired_at)}


def prune(*, root, archive_id, confirm: bool = False, now=None) -> dict:
    """Delete exactly one expired batch; refuses without ``confirm``.

    ``confirm`` is a required argument rather than a default: 硬判据 3 wants a
    call that cannot delete because a caller forgot a flag, and the argparse
    layer passes it straight through. A batch that is **not** expired is refused
    as well — the listing is the authorisation, and "delete this one anyway" is
    how a pin or a fresh batch gets removed by a stale id.
    """
    base = Path(root)
    if not confirm:
        return result("archive_prune", ok=False, code="confirm_required",
                      evidence={"root": str(base), "archive_id": archive_id},
                      errors=[("archive-prune 必须带 --confirm：一次只删一个批次，"
                               "没有 --all")])
    if not str(archive_id or "").strip():
        return result("archive_prune", ok=False, code="batch_required",
                      errors=["archive-prune 需要 --batch <archive_id>"])
    listed = scan(root=base, now=now)
    if not listed["ok"]:
        return result("archive_prune", ok=False, code=listed["code"],
                      evidence=listed["evidence"], errors=listed["errors"])
    row = next((item for item in listed["evidence"]["candidates"]
                if item.get("archive_id") == archive_id), None)
    if row is None:
        return result("archive_prune", ok=False, code="not_expired",
                      evidence={"root": str(base), "archive_id": archive_id,
                                "count": listed["evidence"]["count"]},
                      errors=[(f"{archive_id} 不在到期列表里：pinned、未到期或索引里"
                               "没有它，拒绝删除")])
    target, refusal = _target_path(base, row)
    if refusal:
        return result("archive_prune", ok=False, code="target_refused",
                      evidence={"root": str(base), "archive_id": archive_id,
                                "target": row.get("target")},
                      errors=[refusal])
    at = workbench_archive_index.stamp(time.time() if now is None else now)
    try:
        index = workbench_archive_index.mark_deleted(base, archive_id, at=at)
    except (OSError, ValueError) as exc:
        return result("archive_prune", ok=False, code="mark_failed",
                      evidence={"root": str(base), "archive_id": archive_id},
                      errors=[(f"删除标记未写入（{type(exc).__name__}: {exc}）："
                               "文件未删除，索引未改动")])
    try:
        if target.exists():
            shutil.rmtree(target)
    except OSError as exc:
        return result("archive_prune", ok=False, code="delete_failed",
                      evidence={"root": str(base), "archive_id": archive_id,
                                "target": str(target), "deleted_at": at,
                                "index": str(index)},
                      errors=[(f"目录删除失败（{type(exc).__name__}: {exc}）："
                               "索引已标记 deleted_at，批次内容可能仍在盘上，"
                               "按 evidence.target 手工清理后重跑")])
    return result("archive_prune",
                  evidence={"root": str(base), "archive_id": archive_id,
                            "target": str(target), "deleted_at": at,
                            "bytes": row.get("bytes"), "files": row.get("files"),
                            "index": str(index), "gone": not target.exists()})


def _target_path(base: Path, row: dict) -> tuple[Path, str]:
    """``(path, "")`` when the batch directory is safe to remove; else the reason.

    Three refusals, each naming the value: a missing ``target``, a path that
    resolves outside ``<root>/archive/``, and a path that is that directory
    itself (an ``rmtree`` of ``archive/`` would take every other batch).
    """
    raw = str(row.get("target") or "").strip()
    if not raw:
        return Path(), f"索引条目 {row.get('archive_id')} 没有 target 路径：拒绝猜测目录"
    target = Path(raw)
    try:
        resolved = target.resolve()
    except OSError as exc:
        return Path(), f"{target} 无法解析（{type(exc).__name__}: {exc}）：拒绝删除"
    guard = Path(base) / ARCHIVE_REL
    if not workbench_trash.inside(resolved, guard):
        return resolved, (f"{resolved} 不在 {guard} 之内：索引条目指向归档区之外，"
                          "拒绝删除")
    try:
        if resolved.resolve() == guard.resolve():
            return resolved, f"{resolved} 是归档根目录本身：拒绝删除整个归档区"
    except OSError:
        return resolved, f"{guard} 无法解析：拒绝删除"
    return resolved, ""


def _sized(row: dict) -> dict:
    """``row`` with ``bytes``/``files`` filled from the batch's own manifest.

    The index is written by :func:`workbench_archive_apply` and carries both, so
    this is a repair path for an older or hand-edited entry: a listing without a
    size cannot answer "what will this free", which is the reason to run it.

    An unreadable manifest leaves ``bytes``/``files`` as ``None`` and sets
    ``size_problem`` (QA 7301275750 P2): it used to fill 0, which printed
    "this batch occupies 0 bytes" — indistinguishable from an empty batch. The
    listing sums only real ints, so a batch it could not measure does not make
    the total look smaller than it is.
    """
    if isinstance(row.get("bytes"), int) and isinstance(row.get("files"), int):
        return row
    manifest = Path(str(row.get("manifest") or ""))
    try:
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        counts = doc.get("counts") or {}
        return {**row, "bytes": int(counts.get("bytes") or 0),
                "files": int(counts.get("files") or 0)}
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        known_bytes = row.get("bytes") if isinstance(row.get("bytes"), int) else None
        known_files = row.get("files") if isinstance(row.get("files"), int) else None
        return {**row, "bytes": known_bytes, "files": known_files,
                "size_problem": (f"{manifest} 读不出（{type(exc).__name__}: {exc}）："
                                 "这个批次的大小未知")}


def _created_ts(value) -> float | None:
    """``created_at`` as epoch seconds; ``None`` when it is not a readable stamp.

    ``calendar.timegm``, not ``mktime``: the stamp is written with ``time.gmtime``
    (UTC), so a local-time parse would shift every window by the machine's offset
    — eight hours early on the deployment this was written for, which is the
    difference between "expired" and "still keeping".
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        return None


__all__ = ["ARCHIVE_REL", "DAY_S", "expiry_of", "prune", "scan"]
