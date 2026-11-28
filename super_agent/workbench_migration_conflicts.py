"""What stands in the way of an import: the target-side comparison (#81 2b-1).

Why this module exists
---------------------
§6 criterion 1 is "目标非空且存在冲突时不得覆盖", and answering it is a subject of
its own: it looks at the **target** only, asks one question per member ("is the
thing already there the thing I am about to write"), and decides nothing about the
package's values or about writing. :mod:`workbench_migration_plan` needs that
answer to build a plan, and keeping it there pushed the planner past the 300-line
line with two subjects in one file.

The four shapes of "already occupied", all of them one problem — *this member
cannot be written* — and each reported separately because the operator fixes them
differently:

* **same name, different bytes** — the one §6 names. Not overwritten, never merged.
* **a directory where the package has a file** — joining would raise mid-write.
* **a file where the package has a directory** — every member below it is
  unwritable.
* **a file where the package has a *parent* directory** — the same, one level up,
  and invisible to a top-level check: ``config`` as a file breaks
  ``config/agent.json`` without either name colliding.

"Same bytes" is decided against **what will be written**, not against the package's
copy: a re-run of a migration must compare the target with the rewritten document,
or every re-run reports a conflict with the file it produced itself.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .workbench_backup_create import sha256_file
from .workbench_backup_paths import escape_reason, normalize


def compare(payload: Path, dest: Path, manifest: dict, planned=None):
    """``(conflicts, identical)`` for one package against one target root.

    ``planned`` is ``rel -> bytes`` for the documents whose values will change:
    those are compared with their **new** bytes, everything else with the
    manifest's digest.
    """
    planned = planned or {}
    conflicts: list[dict] = []
    identical: list[str] = []
    blocked = file_parents(payload, dest)
    for rel, blocker in sorted(blocked.items()):
        conflicts.append({"path": rel, "reason": f"父路径 {blocker} 在目标里是文件"})
    skipped = set(blocked)
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel or rel in skipped:
            continue
        here = dest / rel
        if here.is_dir():
            conflicts.append({"path": rel, "reason": "目标是目录，包里是文件"})
            continue
        if not here.is_file():
            continue
        want = sha_bytes(planned[rel]) if rel in planned else str(row.get("sha256") or "")
        got = sha256_file(here)
        if want == got:
            identical.append(rel)
        else:
            conflicts.append({"path": rel, "reason": "同名不同内容",
                              "package": want, "target": got})
    for rel in manifest.get("directories") or []:
        raw = normalize(rel)
        if not raw or raw in skipped:
            continue
        if (dest / raw).is_file():
            conflicts.append({"path": raw, "reason": "目标是文件，包里是目录"})
    conflicts.sort(key=lambda row: row["path"])
    return conflicts, sorted(identical)


def file_parents(payload: Path, dest: Path) -> dict[str, str]:
    """``rel -> the file standing where its parent directory should be``.

    Every member's ancestors are checked against the target. A parent that is a
    *directory* is fine (the write descends into it); a parent that is a **file**
    is unwritable no matter what the member itself looks like, so it is reported
    per member — the operator needs to know which import would fail, not merely
    that one directory is occupied.
    """
    found: dict[str, str] = {}
    for rel in members(payload):
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if (dest / prefix).is_file():
                found[rel] = prefix
                break
    return found


def members(payload: Path) -> list[str]:
    """Every file and directory inside ``payload``, as relative ``/`` paths."""
    if not payload.is_dir():
        return []
    return [path.relative_to(payload).as_posix() for path in payload.rglob("*")]


def escaping(manifest: dict) -> list[str]:
    """Entries the manifest declares that are not members of the package.

    ``verify`` refuses these already; the list is recomputed here because a plan has
    to name them itself — the caller reads one structure, not two.
    """
    rows = [normalize(r.get("path")) for r in manifest.get("files") or []]
    rows += [normalize(r) for r in manifest.get("directories") or []]
    return sorted({rel for rel in rows if rel and escape_reason(rel)})


def sha_bytes(raw: bytes) -> str:
    """``sha256:<hex>`` of bytes already in memory (a document about to be written)."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


__all__ = ["compare", "escaping", "file_parents", "members", "sha_bytes"]
