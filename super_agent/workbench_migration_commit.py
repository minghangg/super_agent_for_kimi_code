"""Putting staged bytes into place — and taking them back out (#81 2b-1).

Why this module exists
---------------------
The last step of §6's flow and the only rollback point in it are one subject: what
this run created, and how to make the target exactly what it was. Keeping them
beside the decision logic in :mod:`workbench_migration_apply` made that file answer
"should I" and "undo it" at once, which is precisely the pairing that goes wrong —
a commit path that is easy to read is a rollback path that is easy to trust.

The invariant the whole module rests on: **preview refused every conflict**, so
every path written here was absent before. That is why "roll back" is "delete what
appeared" rather than "restore what was overwritten", and why nothing in
:func:`cleanup` may touch a path this run did not create.

``created`` is appended to **as each path is made**, never collected afterwards: an
``OSError`` halfway through has to leave behind a list of exactly the paths that now
exist, or the rollback becomes best-effort at the one moment it must be exact.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .workbench_backup_create import PAYLOAD_DIR

#: The prefix of the staging directory a run assembles before moving it in.
STAGE_PREFIX = ".stage-migration-"


def move_in(stage: Path, dest: Path, created: list[str]) -> tuple[int, list[str]]:
    """Place every staged file, recording what this run **created**.

    A file already in the target is **skipped, not replaced**: preview refused
    every differing byte, so an existing file is byte-identical, and rewriting it
    would change the operator's mtime and put a path in ``created`` that a rollback
    must not delete. Returns ``(moved, skipped)`` so the count says what it did.
    """
    payload = stage / PAYLOAD_DIR
    moved: list[str] = []
    skipped: list[str] = []
    ensure_dir(dest, created)
    for path in sorted(payload.rglob("*")):
        rel = path.relative_to(payload).as_posix()
        final = dest / rel
        if path.is_dir():
            ensure_dir(final, created)
            continue
        if final.is_file():
            skipped.append(rel)
            continue
        ensure_dir(final.parent, created)
        created.append(str(final))
        shutil.move(str(path), str(final))
        moved.append(rel)
    mapping = stage / "external-targets.json"
    if mapping.is_file():
        entries = json.loads(mapping.read_text(encoding="utf-8"))
        for item in entries or []:
            source = stage / item["staged_rel"]
            final = Path(item["target_path"])
            label = str(item.get("label") or final.name)
            if final.is_file():
                skipped.append(label)
                continue
            ensure_dir(final.parent, created)
            created.append(str(final))
            shutil.move(str(source), str(final))
            moved.append(label)
    return len(moved), skipped


def ensure_dir(path: Path, created: list[str]) -> None:
    """``mkdir -p`` that records **every** level it creates.

    ``Path.mkdir(parents=True=True)`` creates the whole missing chain and returns
    nothing, so recording only the leaf leaves the intermediate directories behind
    after a rollback — measured: ``config/`` and ``data/`` survived and the target
    root could not be removed because it was no longer empty. The levels are walked
    explicitly here for that reason, and each one is recorded as it is made so a
    failure halfway is still recorded.
    """
    missing: list[Path] = []
    node = path
    while not node.exists():
        missing.append(node)
        if node.parent == node:
            break
        node = node.parent
    for target in reversed(missing):
        target.mkdir(exist_ok=True)
        created.append(str(target))


def cleanup(dest: Path, created: list[str]) -> list[str]:
    """Remove what this run created. Files first, then directories, deepest first.

    Only paths in ``created`` are touched: preview refused every conflict, so a path
    this run did not write was already there and is not ours to delete. The target
    root itself is removed only when it ends up empty — a rollback that deletes a
    directory the operator made would be a failure of its own.
    """
    removed: list[str] = []
    files = [Path(text) for text in created if Path(text).is_file()]
    dirs = [Path(text) for text in created if Path(text).is_dir()]
    # Deepest first: a parent cannot be removed while a child is still there, and
    # ``created`` is recorded in creation order, which is the opposite.
    dirs.sort(key=lambda path: len(path.parts), reverse=True)
    for path in files + dirs:
        try:
            if path.is_file():
                path.unlink()
                removed.append(str(path))
            elif path != dest and path.is_dir() and not any(path.iterdir()):
                path.rmdir()
                removed.append(str(path))
        except OSError:
            # Skip the one that refused and keep going: a rollback that stops on the
            # first refusal leaves more behind than one that reports what it could
            # not remove, and the caller prints the list.
            continue
    if dest.is_dir() and not any(dest.iterdir()) and str(dest) in created:
        try:
            dest.rmdir()
            removed.append(str(dest))
        except OSError:
            pass
    return removed


__all__ = ["STAGE_PREFIX", "cleanup", "ensure_dir", "move_in"]
