"""Where a derived default comes from: one root variable, not three (#P1-1).

A deployment names one directory. Everything below it is derived, in one place,
so the loader, the CLI and the start templates cannot disagree:

* the private file is ``<root>/config/agent.json``;
* the allowlist is ``<root>/allowlist.json``;
* the runtime is ``<root>/data``.

Two ways to name that root, both answering the same: ``$SAFKC_WORKBENCH`` for a
shell, and ``--root`` for one command (``set_root_override``). The override is
kept **in this process only** - a command must not change what the next command
in the same shell resolves, which is what writing ``os.environ`` would do.

An explicit variable or declared key always outranks the derived value: these
functions take it as their first argument and return it unchanged when set. The
pre-#81 ``new_workbench/config/agent.json`` under the checkout stays as the last
compatibility step, and is what a clone with no root at all still reads.
"""
from __future__ import annotations

import os
from pathlib import Path

#: The root named by ``--root`` for this process, or ``None``.
_ROOT_OVERRIDE: Path | None = None


def set_root_override(root) -> None:
    """Point this **process** at ``root`` for the defaults, or clear it."""
    global _ROOT_OVERRIDE
    raw = str(root or "").strip()
    _ROOT_OVERRIDE = Path(os.path.expanduser(raw)).resolve() if raw else None


def root_override() -> Path | None:
    """The ``--root`` named for this process, or ``None``."""
    return _ROOT_OVERRIDE


def root_for_defaults(shared=None) -> Path | None:
    """The root the defaults derive from: ``--root``, then ``$SAFKC_WORKBENCH``."""
    if _ROOT_OVERRIDE is not None:
        return _ROOT_OVERRIDE
    return Path(shared) if shared else None


def config_path(env_name: str, checkout: Path, rel: tuple, shared=None) -> Path:
    """The private file: explicit env, then ``<root>/config/agent.json``, then checkout."""
    raw = (os.environ.get(env_name) or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return config_path_of(root_for_defaults(shared), checkout, rel)


def config_path_of(root: Path | None, checkout: Path, rel: tuple) -> Path:
    """``<root>/config/agent.json``, or the checkout's pre-#81 path."""
    if root is not None:
        return (root / "config" / "agent.json").resolve()
    return Path(checkout).joinpath(*rel).resolve()


def allowlist_file(declared: str, root: Path | None) -> str:
    """The declared allowlist, else ``<root>/allowlist.json`` when it exists.

    Nothing is derived for a file that is not there: the caller's own fallback
    (``cli._repo_allowlist``) owns the public checkout example, and returning a
    path to a file that does not exist would hide that fallback.
    """
    if declared:
        return declared
    if root is None:
        return ""
    candidate = root / "allowlist.json"
    return str(candidate.resolve()) if candidate.is_file() else ""


def state_dir(root: Path | None) -> str:
    """``<root>/data``, or ``""`` when no root is named."""
    return str((root / "data").resolve()) if root is not None else ""


__all__ = ["allowlist_file", "config_path", "root_for_defaults",
           "root_override", "set_root_override", "state_dir"]
