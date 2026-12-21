"""What a workbench is made of, and the skeleton ``init`` writes.

Why this module exists (#81 里程碑 1, QA 7246069904 P1-3)
-------------------------------------------------------
``workbench_service`` was 308 lines: the read half (``inspect``/``validate``)
plus the write half (``init`` plus three floor documents). Those are different
subjects with different failure modes — a reader must never raise for a missing
root, a writer must never leave a half-built skeleton that reports success — so
they get separate files, and the layout constants live beside the writer that
consumes them.

``inspect`` imports :data:`DIRS`/``REQUIRED_DIRS`` from here; that is a data
dependency, not a second writer.

The floors are data, deliberately: they are what a fresh install starts from,
and reviewing them means reading them, not tracing code.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import agent_config, workbench_root, workbench_trash

#: What ``init`` creates, and what ``inspect`` reports on. Relative to the root.
#: ``archive/issues`` is the #81 archive location; ``backups`` is created empty
#: because the重设计 §2 lists it as part of the layout, and a directory nobody
#: creates is a directory every caller has to create.
#:
#: ``trash`` is **absent** here since #151: the bin's address is configurable
#: (``paths.trash_root``, :mod:`super_agent.workbench_trash`), so its name is no
#: longer a layout fact. ``init`` still creates the default one — see
#: :func:`trash_dir` — because a fresh deployment configures nothing.
DIRS = ("config", "data", "state", "handoff", "archive/issues", "backups", "auth",
        "sessions")

#: Required by ``inspect``/``validate`` as "installed", not merely present:
#: a workbench without these was never finished, and every path below it would
#: resolve into directories nothing maintains.
REQUIRED_DIRS = ("config", "data", "handoff")

#: Name of the private document, relative to the root: the same file the loader
#: reads, seen from inside the root (see :data:`workbench_root.CONFIG_REL`).
CONFIG_REL = "/".join(workbench_root.CONFIG_REL)

#: Files ``init`` writes. The ``engine.json`` floor carries ``stage:on-hold``
#: (#81 acceptance 11): a generated workbench whose engine ignores the hold
#: label would start work on held issues, which is worse than not installing.
ENGINE_FLOOR = {
    "role": "supervisor",
    "mode": "observe",
    "state_dir": "data",
    "legacy_state_dir": "",
    "github": {"source": "none", "on_hold_labels": ["stage:on-hold"]},
    "engine": {"creation_mode": "pm_created"},
}

ALLOWLIST_FLOOR = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {},
}

AGENT_FLOOR = {
    "schema_version": agent_config.SCHEMA_VERSION,
    "paths": {"state_dir": "data"},
    # #P1-1: a relative value, anchored at the workbench root by
    # ``session_root.session_root`` -- so a dispatcher started from any cwd
    # creates sessions in ``<root>/sessions``, never in its own directory.
    "agent": {"session_root": "sessions"},
}

#: ``relative path -> floor document``. One table, so a reviewer sees every file
#: a fresh workbench gets in one place.
FLOORS = {CONFIG_REL: AGENT_FLOOR, "engine.json": ENGINE_FLOOR,
          "allowlist.json": ALLOWLIST_FLOOR}


def write_skeleton(root) -> dict:
    """Create ``root``'s directories and floor files; return what was new.

    Does **not** check whether the root was already initialised — that decision
    belongs to the caller that can refuse (``workbench_service.init``), and
    putting it here would let a second caller skip it by calling this instead.
    Existing files are left untouched, so a partially built workbench can be
    completed rather than overwritten.

    The recycle bin is created too, at the address a fresh deployment has: the
    floor document configures nothing, so that is ``<root>/trash``. It is not in
    :data:`DIRS` because it is configurable (#151 P3) and a caller inspecting an
    *existing* deployment must ask :func:`trash_dir`, not this tuple.

    ``OSError`` propagates: a half-built workbench that reports success is what
    makes the next command fail far from here, so the caller turns it into a
    loud failure with the path in the message.
    """
    target = Path(root)
    created: list[str] = []
    for name in DIRS:
        path = target / name
        if not path.is_dir():
            path.mkdir(parents=True, exist_ok=True)
            created.append(f"{name}/")
    bin_path = target / workbench_trash.DEFAULT_NAME
    if not bin_path.is_dir():
        bin_path.mkdir(parents=True, exist_ok=True)
        created.append(f"{workbench_trash.DEFAULT_NAME}/")
    for rel, doc in FLOORS.items():
        path = target / rel
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        created.append(rel)
    return {"root": str(target), "created": created}


def trash_dir(root, doc: dict | None = None) -> tuple[Path, str]:
    """``(path, source)`` for this deployment's recycle bin (#151 P3).

    One call so the four consumers cannot drift: the rule is
    :func:`super_agent.workbench_trash.for_document`. ``doc`` is the private
    document when the caller already read it; ``None`` means "nothing declared",
    which is the default address and is what an ``init``-ed workbench has.
    """
    return workbench_trash.for_document(doc, root=root)


__all__ = ["AGENT_FLOOR", "ALLOWLIST_FLOOR", "CONFIG_REL", "DIRS", "ENGINE_FLOOR",
           "FLOORS", "REQUIRED_DIRS", "trash_dir", "write_skeleton"]
