"""Building and checking the staging area before anything moves (#81 2b-1).

Why this module exists
---------------------
§6's flow has one step between the backup and the move: *write the payload
somewhere else and prove it is right there*. That step is a subject of its own —
it reads a package, obeys the manifest, and raises on anything surprising — and
keeping it inside :mod:`workbench_migration_apply` put two jobs (assemble, then
commit-and-roll-back) in one file over the 300-line line.

Why staging exists at all, restated here because this is where it pays off: a
payload written straight into the target is a half-imported workbench the moment
anything fails, and "half-imported" has no rollback that is simpler than deleting
what appeared. Written under ``.stage-`` on the same volume, the target is either
untouched or complete, and the failure is one ``rmtree``.

Two rules that keep the staged bytes honest:

* **copy from the package, never from the source root** — the package is what
  ``verify`` vouched for; a source directory that kept changing after the backup
  was taken would make this a copy of something nobody checked;
* **serialise rewritten documents through the planner's own renderer** — preview
  hashed those exact bytes, and a second spelling here would make the reconcile
  compare one document against the other.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import workbench_migration_plan
from .workbench_backup_create import PAYLOAD_DIR, sha256_file
from .workbench_backup_paths import escape_reason, normalize


def write(stage: Path, pkg: Path, manifest: dict, revised: dict) -> None:
    """Assemble the payload under ``stage``, with the rewritten documents on top.

    Raises ``OSError`` (a copy failed) or ``ValueError`` (an entry is not a member
    of the package): both mean the stage is unusable, and the caller turns them
    into ``stage_failed`` **before** the target is touched.
    """
    payload = pkg / PAYLOAD_DIR
    target = stage / PAYLOAD_DIR
    target.mkdir(parents=True, exist_ok=True)
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel:
            continue
        reason = escape_reason(rel)
        if reason:
            # Preview refused this already; reaching it here means the manifest was
            # edited between the two calls, which is exactly when to stop.
            raise ValueError(f"清单路径 {rel} {reason}")
        here = target / rel
        here.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(payload / rel, here)
    for rel in manifest.get("directories") or []:
        here = normalize(rel)
        if here:
            (target / here).mkdir(parents=True, exist_ok=True)
    for rel, doc in (revised or {}).items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(workbench_migration_plan._render(doc))


def reconcile(stage: Path, manifest: dict, revised: dict) -> None:
    """Every staged file against what the plan says it should be.

    Two answers for one file: a **rewritten** document must still be the bytes just
    written to it (nothing to compare against — it is new by construction), while an
    **unrewritten** one must still hash to the manifest's digest. Checking the first
    against the manifest would fail every migration that changed a path, and
    skipping the second would let a copy error through.
    """
    payload = stage / PAYLOAD_DIR
    rewritten = set((revised or {}).keys())
    for row in manifest.get("files") or []:
        rel = normalize(row.get("path"))
        if not rel or rel in rewritten:
            continue
        target = payload / rel
        if not target.is_file():
            raise ValueError(f"{rel} 暂存区缺失")
        got = sha256_file(target)
        if got != str(row.get("sha256") or ""):
            raise ValueError(f"{rel} 暂存后 hash 与清单不符（{got[:19]}…）")
    for rel in rewritten:
        if not (payload / rel).is_file():
            raise ValueError(f"{rel} 改写后未写入暂存区")


__all__ = ["reconcile", "write"]
