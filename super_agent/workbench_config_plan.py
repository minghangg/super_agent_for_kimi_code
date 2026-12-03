"""The primitives every configuration plan shares (#151).

Why this module exists
----------------------
``workbench_config_ops`` started as one file and reached 495 logic lines with
three subjects inside it: the project table, the role/model/display edits, and
the two imports. They answer different questions and fail in different
directions — a bad project entry is a validation refusal, a bad import is a
cross-file merge — so they get one module each, and the three things they all
need live here.

What "all need" means, precisely:

* :data:`IMMEDIATE` / :data:`NEEDS_RESTART` / :data:`NEXT_DISPATCH` — ruling B's
  three classes. 判据 9 refuses a writable field without one, so this is not a
  label: it is a required part of every plan.
* :func:`plan` — the one shape a planner returns. Keeping it in one place is what
  makes "preview is the plan rendered" true: the service never inspects a
  planner's private dict.
* :func:`rel` — a root-relative path for every response, so no body ever carries
  an absolute path into the deployment.

Nothing here writes, reads a document, or knows an operation name.
"""
from __future__ import annotations

from pathlib import Path

#: 档 A: the engine reads the allowlist every round, so a saved project table is
#: in force before the next round.
IMMEDIATE = "immediate"
#: 档 B: ``agent.json`` is read once at start; a saved value is inert until the
#: engine restarts. The 2026-11-29 measurement (config 04:06, engine 01:42) is the
#: reason this marker exists at all.
NEEDS_RESTART = "restart"
#: A new model profile is read when the next session is dispatched; nothing in
#: flight changes.
NEXT_DISPATCH = "next_dispatch"


def rooted(root, rel: str) -> Path:
    """``<root>/<rel>`` — one spelling for "a path below the workbench"."""
    return Path(root) / rel


def plan(*, target: str, document: dict, restart: str, warnings=None,
         errors=None, code: str = "ok", extra=None) -> dict:
    """One planner's answer, in the one shape the service consumes.

    ``document`` is the whole file **after** the edit, never a patch: the service
    writes exactly this, and a patch would make preview and apply two different
    renderings of the same change. A refusal still carries a ``target`` and a
    ``restart`` — 判据 9 asks every field to declare its class even when the body
    that tried to change it was rejected.
    """
    return {"ok": not errors, "code": code, "target": target,
            "document": document, "restart": restart,
            "warnings": list(warnings or []), "errors": list(errors or []),
            "rows": [], "evidence": dict(extra or {})}


def rel(root, path) -> str:
    """``path`` below ``root`` as a ``/``-joined string; unchanged when outside."""
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def tree_state(root) -> dict:
    """``rel -> (mtime_ns, size)`` for every entry under ``root`` (判据 5)。

    The measurement a preview's zero-write proof is written in. ``lstat`` rather
    than ``stat`` so a symlink is compared as itself; an unreadable entry is
    recorded by name with a marker rather than skipped, because a preview that
    quietly ignored a directory it could not stat would be measuring less than it
    claims. Lives here because it reads a tree and nothing else — the service
    calls it, it does not know what a plan is.
    """
    base = Path(root)
    out: dict = {}
    for path in sorted(base.rglob("*")):
        try:
            stat = path.lstat()
        except OSError:
            out[path.relative_to(base).as_posix()] = ("unreadable", 0)
            continue
        out[path.relative_to(base).as_posix()] = (stat.st_mtime_ns, stat.st_size)
    return out


__all__ = ["IMMEDIATE", "NEEDS_RESTART", "NEXT_DISPATCH", "plan", "rel", "rooted",
           "tree_state"]
