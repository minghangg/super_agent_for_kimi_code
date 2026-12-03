"""Where a package file lands: one containment rule for every import path (#179).

Why this module exists
----------------------
A package names its files as strings, and a string is not a location. The first
version compared the **name** against the prefix ``auth/`` and then joined it to
the root with ``Path(root) / name``. Two things slipped through that, both measured
by QA on the live code (cid 7385400228):

* ``../escape.json`` — written one level **above** the workbench root;
* ``x/../auth/github.env`` — the prefix check saw ``x/``, and the join resolved
  back into ``auth/``, so a credential file was written by an import.

The rule is therefore one function, applied **after** resolution:

    candidate = (Path(root) / rel).resolve()
    candidate.relative_to(Path(root).resolve())      # ValueError ⇒ refuse

and the ``auth/`` question is asked of the **resolved** path, never of the name.
Both callers (the import planner and the export's own reader) go through this, so
"is this inside the deployment" cannot be answered two ways.

Nothing here writes.
"""
from __future__ import annotations

from pathlib import Path

#: The credential directory's name. A **segment** of a resolved path, which is why
#: it is checked after resolution: ``x/../auth`` is the same directory as ``auth``.
AUTH_SEGMENT = "auth"

#: Longest relative name a package may carry. A guard against a path built from a
#: runaway string, not a policy about how deep a workbench may nest.
MAX_REL_LEN = 512


def contained(root, rel: str) -> tuple[Path | None, str]:
    """``(path, "")`` when ``rel`` lands inside ``root``; ``(None, reason)`` when not.

    ``resolve()`` is what makes this a rule rather than a string test: it collapses
    ``..``, follows a symlink, and answers the question the caller actually has
    ("which file will be written") instead of the one the text suggests.
    """
    text = str(rel or "")
    if not text.strip():
        return None, "文件名为空"
    if len(text) > MAX_REL_LEN:
        return None, f"路径过长（{len(text)} 字符，上限 {MAX_REL_LEN}）"
    base = Path(root).resolve()
    try:
        candidate = (base / text).resolve()
    except (OSError, ValueError) as exc:
        return None, f"{text!r} 解析失败：{type(exc).__name__}: {exc}"
    try:
        candidate.relative_to(base)
    except ValueError:
        return None, (f"{text!r} 解析后落在工作台根之外（{candidate}）："
                      "导入只写本部署之内")
    return candidate, ""


def under_auth(path) -> bool:
    """Whether a **resolved** path sits in an ``auth/`` directory.

    Checked on every segment, not just the first: ``data/auth/x`` is the same
    hazard as ``auth/x``, and that is the rule the backup's exclusion already
    carries (``workbench_backup_plan.is_excluded``).
    """
    return AUTH_SEGMENT in Path(path).parts


def root_label(root, path) -> str:
    """``path`` relative to ``root`` as ``/``-joined text; unchanged when outside.

    A response never carries a deployment's absolute path, and every package
    label is built here so that rule is spelled once.
    """
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


__all__ = ["AUTH_SEGMENT", "MAX_REL_LEN", "contained", "root_label", "under_auth"]
