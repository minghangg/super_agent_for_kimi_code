"""Where the recycle bin lives: one declared key, one default, four consumers.

Why this module exists (#151 P3, user ruling 2026-11-29)
-------------------------------------------------------
The artifact design (``docs/design-philosophy/05-artifact-recycle-bin.zh.md``)
puts the bin at a directory **inside** the workbench root and names it ``trash``
in four separate places. The user then asked for the address to be configurable,
shared by every project: 「配置里，可设置垃圾箱的地址。（所有项目共用）」.

Four consumers read it, and each of them was spelling the rule out again:

* :mod:`super_agent.workbench_layout` built the directory during ``init``;
* :mod:`super_agent.workbench_archive_scan` treated it as the ``artifacts``
  source;
* :mod:`super_agent.workbench_backup_plan` excluded it by directory *name*;
* :mod:`super_agent.cli_workbench` printed ``<root>/trash`` unconditionally.

Four spellings is three chances to disagree, so the rule lives here and the four
call this.

The ordering is the one every other declared path uses
(:func:`super_agent.config_paths.declared` plus an anchor): an absolute value is
used as written, a relative one resolves against the **workbench root** — never
the process working directory, because the same command run from two places
would then name two bins.

**Unconfigured keeps the old answer.** A deployment that never writes the key
gets ``<root>/trash`` and ``source="default"``, so nothing has to migrate. The
source travels beside the path because "the page shows ``D:/t`` and nobody knows
where that came from" is the failure this key is meant to make debuggable.
"""
from __future__ import annotations

import os
from pathlib import Path

#: The declared key. In ``paths`` -- a sibling of ``state_dir``/``engine_state_dir``
#: /``project_env_dir``, because it is a path the deployment chose, not a policy.
KEY = "paths.trash_root"

#: The directory name the layout used before the key existed, and the answer for
#: a deployment that does not configure one.
DEFAULT_NAME = "trash"

#: Where a value came from. Two values, not three: the environment layer is the
#: loader's business, and by the time a caller asks here the document already
#: answered.
SOURCE_CONFIG = "config"
SOURCE_DEFAULT = "default"


def declared(doc) -> str:
    """The key's text from ``doc``; ``""`` when absent or blank.

    Read from the **document being described**, never the ambient loader: a page
    inspecting another root must not report this checkout's bin. Same rule as
    ``workbench_service.inspect``'s other declared values.
    """
    paths = (doc.get("paths") or {}) if isinstance(doc, dict) else {}
    if not isinstance(paths, dict):
        return ""
    raw = paths.get("trash_root")
    return str(raw or "").strip()


def resolve(raw, *, root) -> tuple[Path, str]:
    """``(path, source)`` for a declared value; unconfigured means the default.

    ``~`` is expanded because a declared path is a person's path written by hand.
    A relative value is anchored at ``root``: that is the deployment, and it is
    what makes ``{"trash_root": "recycle"}`` mean ``<root>/recycle`` rather than
    ``<cwd>/recycle`` (#98 P0-1's failure, one key over).
    """
    text = str(raw or "").strip()
    base = Path(root)
    if not text:
        return base / DEFAULT_NAME, SOURCE_DEFAULT
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        path = base / path
    return path, SOURCE_CONFIG


def for_document(doc, *, root) -> tuple[Path, str]:
    """``resolve`` for a whole document: the shape every consumer wants."""
    return resolve(declared(doc), root=root)


def probe(path) -> dict:
    """``{exists, is_dir, writable, problem}`` for the bin -- loudly, never guessed.

    ``problem`` is non-empty when the configured directory cannot be used, so a
    caller prints a WARN instead of rendering an empty directory it never read
    (#151 判据 5, same discipline as #155's run-path check). A directory that does
    not exist yet is *reported* rather than refused: the bin is created on first
    use, and refusing an absent bin would block every fresh deployment.
    """
    target = Path(path)
    out = {"path": str(target), "exists": target.exists(),
           "is_dir": target.is_dir(), "writable": False, "problem": ""}
    if not out["exists"]:
        out["problem"] = (f"回收站目录不存在：{target}"
                          "（首次使用时才创建；确认地址是否写错）")
        return out
    if not out["is_dir"]:
        out["problem"] = f"回收站地址是一个文件，不是目录：{target}"
        return out
    out["writable"] = os.access(target, os.W_OK)
    if not out["writable"]:
        out["problem"] = f"回收站目录不可写（无权限）：{target}"
    return out


def inside(path, base) -> bool:
    """True when ``path`` equals ``base`` or sits below it (case-insensitive)."""
    try:
        Path(path).resolve().relative_to(Path(base).resolve())
        return True
    except (ValueError, OSError):
        return False


def relative_to(path, base) -> str:
    """``path`` below ``base`` as a ``/``-joined relative string; ``""`` otherwise.

    The one spelling the backup's exclusion list needs: an **exact** relative
    path, so ``walk`` can match one directory instead of a name at any depth
    (QA P0-4).
    """
    try:
        return Path(path).resolve().relative_to(Path(base).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


#: Top-level entries every backup walks (``workbench_backup_plan.FULL_TOP``).
#: Duplicated as data rather than imported: this module must not depend on the
#: backup writer, and the case that pins the two together is in the #151 suite.
PACKED_TOPS = ("config", "engine.json", "allowlist.json", "allowlist.local.json",
               "handoff", "data", "state")


def shadows_packed(path, root) -> str:
    """The packed top-level entry ``path`` covers, or ``""``.

    A bin at ``<root>`` itself, or at a directory the backup walks, would take
    that whole subtree out of every package — and the package would still verify
    clean, because the manifest is built from the walk (QA P0-4).
    """
    rel = relative_to(path, root)
    if not rel:
        return ""
    head = rel.split("/", 1)[0]
    return head if head in PACKED_TOPS else ""


def inside_cwd_warning(path, project_cwds) -> str:
    """A sentence when the bin sits inside a project's working tree, else ``""``.

    The artifact design (``:103``) says the bin does not enter a project's Git
    working tree. That is a rule about a **choice**, so the write path warns
    rather than refusing: an operator may legitimately put the bin under a
    checkout that is not versioned, and a refusal would make the address
    unsettable for them. The sentence names the project so it can be acted on.
    """
    for cwd in project_cwds or ():
        text = str(cwd or "").strip()
        if text and inside(path, text):
            return (f"回收站地址 {path} 落在项目工作树 {text} 内："
                    "设计稿 :103 要求不进入项目 Git 工作树，请另选目录")
    return ""


__all__ = ["DEFAULT_NAME", "KEY", "PACKED_TOPS", "SOURCE_CONFIG",
           "SOURCE_DEFAULT", "declared",
           "for_document", "inside", "inside_cwd_warning", "probe", "relative_to",
           "resolve", "shadows_packed"]
