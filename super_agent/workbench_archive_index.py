"""``archive/index.json``: references only, never content (#81 2b-2, §7).

Why this module exists
---------------------
§7 gives the index one job and one prohibition: "``archive/index.json`` 只存索引和
引用，不复制长正文". Both halves are structural, not stylistic:

* **references only.** A batch entry carries ``archive_id``, kind, source,
  target, file count, bytes, hash, timestamps and the retention policy — nine
  facts a reporter can render without opening a single archived file. Per-file
  rows live in the batch's own ``manifest.json`` beside its bytes; putting them
  here would make the index grow with the archive itself, and rebuilding the
  index (§7's "索引损坏可重建") would mean reading every batch.
* **no content.** Nothing in this module writes a byte of an archived file. A
  test asserts the index holds no file body, which is what makes the rule
  enforceable rather than a convention.

The index is derived state. If it is lost, the batches' manifests rebuild it —
so a broken index is a repairable condition, and :func:`load` reports it instead
of silently starting from an empty list (that would append a fresh batch to a
history that is still on disk).

Retention is **recorded here, enforced elsewhere** (#161). §7 closes with "自动删除
不在本单开放，清理永远另走清单和授权", and the artifact design
(``05-artifact-recycle-bin``) gives the two policy names used here: ``scratch``
7 days, ``evidence`` 30 days, ``pinned`` never.

Since #161 the record has a consumer, but not in this module:
:mod:`super_agent.workbench_archive_prune` reads it to list expired batches and,
after per-batch confirmation, deletes one. This file still holds **no delete
call** — it writes the index, including the ``deleted_at`` stamp the pruner
takes *before* removing anything, because that order is what makes a half-done
prune visible instead of silent.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .store import atomic_write_text

#: Where the index lives, relative to the workbench root (§2 layout).
INDEX_REL = ("archive", "index.json")

#: Format version of the index document itself.
FORMAT_VERSION = 1

#: The one batch filename a reader can predict, inside ``<target>/<archive_id>/``.
MANIFEST_NAME = "manifest.json"

#: ``policy -> days``; ``None`` means "never expires". Both names and numbers
#: come from the artifact design's retention table (§7 of that document).
RETENTION_DAYS = {"scratch": 7, "evidence": 30, "pinned": None}

#: Default policy per archive kind: process records are kept as evidence, the
#: recycle root holds scratch material by definition.
DEFAULT_POLICY = {"issues": "evidence", "artifacts": "scratch"}

#: The keys one batch entry may carry. Anything else in a hand-written index is
#: dropped on the next write, which keeps the file's shape reviewable.
#:
#: ``deleted_at`` (#161) is here rather than added later by a prune module's own
#: writer: :func:`append` rebuilds every row from this tuple, so a key missing
#: from it is dropped on the next archive — a deleted batch would reappear as
#: live. One list, one shape.
ENTRY_KEYS = ("archive_id", "kind", "source", "target", "files", "bytes",
              "sha256", "created_at", "retention", "manifest", "deleted_at")


def index_path(root) -> Path:
    return Path(root).joinpath(*INDEX_REL)


def load(root) -> tuple[dict, str]:
    """``(document, problem)``. A missing index is an empty one, not a problem.

    ``problem`` is non-empty when the file exists but cannot be read as an index:
    appending to that would overwrite a history still sitting on disk, so the
    caller refuses and names the file.
    """
    path = index_path(root)
    if not path.is_file():
        return _empty(), ""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _empty(), f"{path} 读不出（{type(exc).__name__}: {exc}）"
    if not isinstance(doc, dict):
        return _empty(), f"{path} 顶层应是 JSON 对象，实际是 {type(doc).__name__}"
    batches = doc.get("batches")
    if batches is not None and not isinstance(batches, list):
        return _empty(), f"{path} 的 batches 应是列表，实际是 {type(batches).__name__}"
    doc.setdefault("schema_version", FORMAT_VERSION)
    doc.setdefault("batches", [])
    return doc, ""


def entry(*, archive_id: str, kind: str, source: str, target: str,
          files: int, total_bytes: int, sha256: str, created_at: str,
          retention: dict, manifest: str) -> dict:
    """One batch entry, in the only shape the index may hold.

    ``deleted_at`` is written as ``None`` rather than left absent: the entry's
    field set is what #81 asserts an index holds, and a key that appears only
    after a prune would make "not deleted" and "written by an older version"
    the same bytes. ``None`` means "still here", which is the truth at archive
    time.
    """
    return {"archive_id": archive_id, "kind": kind, "source": source,
            "target": target, "files": int(files), "bytes": int(total_bytes),
            "sha256": sha256, "created_at": created_at,
            "retention": retention, "manifest": manifest, "deleted_at": None}


def retention_for(kind: str, policy=None, *, doc: dict | None = None) -> dict:
    """The retention record for one batch; ``policy`` defaults per kind.

    ``expires_at`` counts from the archive's own creation, because the Issue's
    close time is not an input of this operation. The artifact design dates
    retention from the later of "last used" and "Issue closed"; recording the
    archive time is the conservative stand-in.

    ``doc`` is the workbench's own document (#161): a configured
    ``retention.<policy>`` becomes the recorded day count, so a batch archived
    under a 1-day policy says 1 rather than the built-in 30. Absent or
    unconfigured, the shipped table answers — an archive is not where a
    configuration typo should first surface, and ``config.validate`` has already
    refused one at load time.
    """
    from . import workbench_retention

    name = str(policy or "").strip() or DEFAULT_POLICY.get(kind, "evidence")
    if name not in RETENTION_DAYS:
        raise ValueError(f"保留策略只能是 {', '.join(sorted(RETENTION_DAYS))}，"
                         f"实际 {name!r}")
    return {"policy": name,
            "days": workbench_retention.table(doc or {}).get(name,
                                                             RETENTION_DAYS[name])}


def stamp(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def append(root, row: dict) -> Path:
    """Write ``doc + row`` back atomically; returns the index path.

    Atomic because the index is the archive's only navigational document: a
    half-written one loses every batch name, and the batches themselves would
    still be on disk under directories nobody can enumerate from the file.
    """
    doc, problem = load(root)
    if problem:
        raise ValueError(problem)
    clean = {key: row[key] for key in ENTRY_KEYS if key in row}
    doc["batches"] = list(doc.get("batches") or []) + [clean]
    doc["schema_version"] = FORMAT_VERSION
    path = index_path(root)
    atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=1,
                                       sort_keys=True) + "\n")
    return path


def mark_deleted(root, archive_id: str, *, at: str) -> Path:
    """Stamp ``deleted_at`` on one batch and write the index back (#161).

    Written **before** any file is removed (硬判据 4): the stamp is the only
    record that survives a crash between the mark and the ``rmtree``, and a
    prune that deleted files without leaving a trace would make the next reader
    treat a missing batch as "never archived".

    Refuses an unknown id rather than appending a stub: a stamp on a batch the
    index does not have would be a claim about nothing, and the caller's
    confirmation was for a specific id.
    """
    doc, problem = load(root)
    if problem:
        raise ValueError(problem)
    rows = doc.get("batches") or []
    for row in rows:
        if isinstance(row, dict) and str(row.get("archive_id")) == archive_id:
            row["deleted_at"] = at
            path = index_path(root)
            atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=1,
                                               sort_keys=True) + "\n")
            return path
    raise ValueError(f"索引里没有批次 {archive_id!r}：拒绝为不存在的批次打删除标记")


def write_manifest(row: dict, files: list[dict], *, batch: Path,
                   blocked: list[dict] | None = None) -> Path:
    """Write the batch's own ``manifest.json`` — the per-file record the index omits.

    The split is the §7 rule taken seriously: the index names the batch, and the
    batch names its files. Two consequences follow, and both are why this lives
    in the index module rather than the writer — the file whose shape this is
    owns the one function that produces it:

    * the index stays small no matter how many files are archived, so rebuilding
      it needs only the manifests;
    * a reader who has a batch directory can verify it without the index at all.

    Same two names 2a's packages use (``manifest.json`` beside ``files/``) so a
    person who has read one package knows where the hashes live in an archive.
    """
    from .workbench_backup_create import FORMAT_VERSION as PKG_FORMAT

    document = {
        "format_version": PKG_FORMAT,
        "archive_id": row["archive_id"],
        "created_at": row["created_at"],
        "kind": row["kind"],
        "source": row["source"],
        "target": str(batch),
        "contains_credentials": False,
        "counts": {"files": len(files),
                   "bytes": sum(int(item["bytes"]) for item in files),
                   "directories": 0},
        "files": [{"path": item["path"], "bytes": int(item["bytes"]),
                   "sha256": item["sha256"]} for item in files],
        "blocked": [{"path": item["path"], "reason": item["reason"]}
                    for item in (blocked or [])],
        "retention": row["retention"],
    }
    path = Path(batch) / MANIFEST_NAME
    atomic_write_text(path, json.dumps(document, ensure_ascii=False, indent=1,
                                       sort_keys=True) + "\n")
    return path


def _empty() -> dict:
    return {"schema_version": FORMAT_VERSION, "batches": []}


__all__ = ["DEFAULT_POLICY", "ENTRY_KEYS", "FORMAT_VERSION", "INDEX_REL",
           "MANIFEST_NAME", "RETENTION_DAYS", "append", "entry", "index_path",
           "load", "mark_deleted", "retention_for", "stamp", "write_manifest"]
