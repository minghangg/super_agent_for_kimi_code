"""Zero-write proof for targets outside the workbench root (external write contract).

The root's own proof walks ``root.rglob('*')``. An external target must not
cause a walk of another checkout: only the target and its parent directory are
read, and only their existence, ``mtime_ns``, ``size`` and ``st_ino`` are
compared. ``atime`` is deliberately absent: reading the file for a preview may
legally update it on some filesystems, and comparing it would report a write
where none happened.
"""
from __future__ import annotations

import os
from pathlib import Path


def path_meta(path) -> dict:
    """Existence/mtime/size/inode for one path — never ``atime``."""
    target = Path(path)
    try:
        stat = os.stat(target)
    except FileNotFoundError:
        return {"exists": False, "mtime_ns": None, "size": None, "st_ino": None}
    except OSError:
        return {"exists": True, "mtime_ns": None, "size": None, "st_ino": None}
    return {"exists": True, "mtime_ns": stat.st_mtime_ns, "size": stat.st_size,
            "st_ino": stat.st_ino}


def snapshot(path) -> dict:
    """Metadata for the target and its parent directory (no tree walk)."""
    target = Path(path)
    return {"target": path_meta(target), "parent": path_meta(target.parent)}


def changed(before: dict, after: dict) -> bool:
    return before != after


def within_root(root, path) -> bool:
    """Whether ``path`` resolves below ``root``."""
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


__all__ = ["changed", "path_meta", "snapshot", "within_root"]
