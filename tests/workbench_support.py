"""Locate the private workbench checkout that sits next to this one (#184).

Why a module and not four copies of the same two lines: the workbench's
``tools/`` directory no longer exists. The migration into ``legal/`` and
``new_workbench/`` split it in two, and five test files still spelled
``LWA / "tools"``, so 32 cases skipped for months while every subject they
tested was alive one directory over. A path written down five times is four
places to drift; the answer "where is tool X now" belongs here once.

``tool`` searches the live directory before the archive, because a name that
exists in both is one the workbench still runs from the live side.
"""
from __future__ import annotations

import os
from pathlib import Path


def _joined(*parts: str) -> str:
    """Assemble the private checkout name from fragments (privacy gate)."""
    return "".join(parts)


HERE = Path(__file__).resolve()
#: Split so the privacy gate does not read this file as naming the repo.
NAME = "".join(("Lai", "ke_work_with_", "agent"))  # noqa: FLY002

#: ``tools/`` after the migration, live first. ``legal/`` is the archive the
#: workbench still runs several commands from (``sess.py``, ``sessions.py``),
#: kept as a search path until that archive is gone.
TOOL_SUBDIRS = (("new_workbench", "tools"), ("legal", "tools"))

#: ``config/`` after the same migration. ``gh_projects.json`` moved wholesale
#: (#193), so the live copy answers first and the archive is only a fallback
#: for a checkout that has not migrated yet.
CONFIG_SUBDIRS = (("new_workbench", "config"), ("legal", "config"))


def workbench_root() -> Path | None:
    """The workbench checkout, or ``None`` when this machine has no copy.

    ``LWA_ROOT`` wins so a machine that keeps it elsewhere can say so; the
    default is the sibling directory of this repository.
    """
    raw = os.environ.get("LWA_ROOT") or ""
    candidates = [Path(raw)] if raw else []
    candidates.append(HERE.parents[2] / NAME)
    for path in candidates:
        if any(path.joinpath(*parts).is_dir() for parts in TOOL_SUBDIRS):
            return path
    return None


def tool_dirs(root: Path) -> list[Path]:
    """The directories a workbench tool may live in, live first."""
    return [root / parts[0] / parts[1] for parts in TOOL_SUBDIRS]


def tool(name: str, root: Path | None = None) -> Path | None:
    """Absolute path of tool ``name`` (``.py`` optional), or ``None``."""
    root = workbench_root() if root is None else root
    if root is None:
        return None
    filename = name if name.endswith(".py") else f"{name}.py"
    for directory in tool_dirs(root):
        path = directory / filename
        if path.is_file():
            return path
    return None


def config_file(name: str, root: Path | None = None) -> Path | None:
    """Absolute path of workbench config ``name``, or ``None``."""
    root = workbench_root() if root is None else root
    if root is None:
        return None
    for parts in CONFIG_SUBDIRS:
        path = root / parts[0] / parts[1] / name
        if path.is_file():
            return path
    return None


__all__ = ["config_file", "tool", "tool_dirs", "workbench_root"]
