"""Rewriting the old machine's paths out of a migrated configuration (#81 2b-1).

Why this module exists
----------------------
§6 of the重设计 has one hard criterion that is entirely about *values*: "旧机器
绝对路径不得进入新配置". Nothing else in 2a answers that question — the package
holds bytes, and a package whose ``engine.json`` says ``D:/old/box/data`` restores
cleanly and then runs against a directory that does not exist. So the migration
needs a value-level rewrite, and it must be pure: :mod:`workbench_migration_plan`
asks "what would change" and :mod:`workbench_migration_apply` writes the answer
later. Splitting them keeps the preview honest — a preview that writes is a
preview nobody can run twice.

The three outcomes, and why only one of them refuses
---------------------------------------------------
* **under the source root** — becomes relative to it. This is the ordinary case
  and the whole point: a relative value follows the workbench to its new place.
* **named explicitly by ``--remap OLD=NEW``** — becomes relative to ``NEW`` when
  that lies inside the new root, else stays absolute at ``NEW``. Both are honest:
  neither carries the old machine's path.
* **anything else** — ``unresolved``. The tool cannot invent a mapping, and
  guessing "drop it" would silently unwire a deployment. A path the operator must
  decide about is a refusal with the key named, per §6's fifth hard criterion.

Relative values are **not** rewritten. A value written as ``new_workbench/x``
resolves against *the checkout*, not against the workbench (``workbench_root
.anchor_for_value``), so its meaning on the new machine is a question about where
the checkout lives — not about the old absolute path. The plan reports those as
warnings: rewriting them would change semantics, and silently keeping them would
hide the one case where "it moved but still works" is false.

Which keys are paths is a **suffix table**, not a list of every key in every
deployment. ``_dir``/``_file``/``_root`` plus a few bare names covers every path
``agent_config`` declares while leaving ``github.projects`` (owner/repo) and
``autostart.tasks`` (task names) alone — those would otherwise be rewritten for
containing a slash, which is the sort of over-reach that makes an operator stop
trusting the tool.
"""
from __future__ import annotations

import os
from pathlib import PurePosixPath

from .workbench_backup_paths import is_absolute, normalize

#: Suffixes that make the **last** segment of a dotted key a path.
PATH_SUFFIXES = ("_dir", "_file", "_root")

#: Bare names that are paths without one of the suffixes above.
PATH_NAMES = frozenset({"cwd", "path", "root", "trunk_dir", "workdir"})

#: Prefix the pre-#81 layout lived under. A relative value starting with it
#: resolves against the checkout, so it is reported rather than rewritten.
CHECKOUT_LAYOUT_PREFIX = "new_workbench"

#: Where a rewrite landed. ``ok`` is True only for the two that carry no old path.
CHANGED = ("relativised", "remapped")


def is_path_key(dotted: str) -> bool:
    """True when the value at ``dotted`` names a path."""
    leaf = str(dotted or "").rsplit(".", 1)[-1]
    return leaf in PATH_NAMES or leaf.endswith(PATH_SUFFIXES)


def _key(path) -> str:
    """``C:/x`` compared the way the filesystem compares it on this platform.

    ``normcase`` lowercases on Windows **and** turns ``/`` into ``\\``; the
    separator is undone afterwards so the comparison below can always append
    ``/``. Skipping that step made ``D:/old/wb/data`` compare as
    ``d:\\old\\wb\\data`` against a prefix ``d:\\old\\wb/`` and report "not under
    the source root" — measured, and it sent every path under the root to
    ``unresolved``.
    """
    text = str(path).replace("\\", "/").rstrip("/")
    return os.path.normcase(text).replace("\\", "/")


def relative_to(value, base) -> str:
    """``value`` as a ``/``-joined path under ``base``, or ``""`` if not under it.

    Compared with :func:`os.path.normcase` because Windows paths are
    case-insensitive: a package that says ``d:/Box`` and a root at ``D:/box``
    name one directory, and reporting "not under" would send the operator to
    hand-edit a value that was already correct.
    """
    text = str(value or "").strip().replace("\\", "/")
    root = str(base or "").strip().replace("\\", "/").rstrip("/")
    if not text or not root:
        return ""
    if _key(text) == _key(root):
        return ""
    if not _key(text).startswith(_key(root) + "/"):
        return ""
    return text[len(root):].lstrip("/")


def rewrite_value(raw, *, source_root, target_root, remaps=None):
    """``(value, kind, detail)`` for one declared path.

    ``kind`` is one of ``"unchanged"``, ``"relativised"``, ``"remapped"`` or
    ``"unresolved"``; ``detail`` names the rule that decided, so the plan can say
    *why* a value stayed or moved instead of printing a diff of two strings.
    """
    text = str(raw or "").strip()
    if not text:
        return raw, "unchanged", ""
    if not is_absolute(text):
        if normalize(text).split("/", 1)[0] == CHECKOUT_LAYOUT_PREFIX:
            return raw, "unchanged", "legacy_checkout_relative"
        return raw, "unchanged", ""
    inner = relative_to(text, source_root)
    if inner:
        return inner, "relativised", f"under source root: {inner}"
    for old, new in (remaps or {}).items():
        rest = relative_to(text, old)
        if not rest and _key(text) != _key(old):
            continue
        placed = str(PurePosixPath(str(new).replace("\\", "/")) / rest) if rest \
            else str(new).replace("\\", "/")
        within = relative_to(placed, target_root)
        return (within, "remapped", f"{old} -> {new}") if within else \
            (placed, "remapped", f"{old} -> {new} (kept absolute)")
    return raw, "unresolved", "绝对路径不在源根下，也没有 --remap 说明它迁到哪"


def walk(doc, prefix: str = ""):
    """Yield ``(dotted_key, value)`` for every path-bearing leaf in ``doc``.

    Recursive over mappings only. A list of strings is **not** descended: the
    lists in a private file are supervisor keys and project tables, and treating
    each element as a path would rewrite names that merely contain a slash.
    """
    if isinstance(doc, dict):
        for name in sorted(doc):
            dotted = f"{prefix}.{name}" if prefix else str(name)
            value = doc[name]
            if isinstance(value, dict):
                yield from walk(value, dotted)
            elif isinstance(value, str) and is_path_key(dotted):
                yield dotted, value


def rewrite_document(doc, *, source_root, target_root, remaps=None,
                     pinned=None) -> dict:
    """Apply :func:`rewrite_value` to every path leaf; return the audit record.

    The document is **not** mutated: the copy is returned alongside the changes so
    the caller decides when a new value reaches disk. ``changes`` lists only the
    leaves that moved, because a preview that prints every unchanged key is a
    preview nobody reads.

    ``pinned`` names the leaves an explicit ``--remap`` already answers. Such a
    leaf is **skipped**: reporting it as ``unresolved`` made a preview refuse a
    restore the operator had just given the answer for (measured — the change
    row said the new path, the unresolved row still quoted the old one, and the
    run stopped at ``preview_refused``).
    """
    out = _copy(doc)
    changes: list[dict] = []
    unresolved: list[dict] = []
    warnings: list[str] = []
    pinned = dict(pinned or {})
    for dotted, raw in walk(doc):
        if _pinned(dotted, pinned):
            continue
        value, kind, detail = rewrite_value(
            raw, source_root=source_root, target_root=target_root, remaps=remaps)
        if kind in CHANGED:
            _assign(out, dotted, value)
            changes.append({"key": dotted, "before": raw, "after": value,
                            "rule": kind, "detail": detail})
        elif kind == "unresolved":
            unresolved.append({"key": dotted, "value": raw, "detail": detail})
        elif detail == "legacy_checkout_relative":
            warnings.append(f"{dotted}={raw} 按检出解析（__PREFIX__/... 写法），"
                            "迁移后仍指向检出，不改写".replace(
                                "__PREFIX__", CHECKOUT_LAYOUT_PREFIX))
    return {"doc": out, "changes": changes, "unresolved": unresolved,
            "warnings": warnings}


def _pinned(dotted: str, pinned: dict) -> bool:
    """True when ``dotted`` is a leaf a caller's ``--remap`` already answers.

    Matching is by suffix (``rust.cwd`` answers ``projects.rust.cwd``), the same
    rule :func:`super_agent.deployment_bindings.apply_overrides` uses, so the
    rewrite and the override cannot disagree about which leaf they mean.
    """
    return any(dotted == key or dotted.endswith("." + key) for key in pinned)


def residual_hits(doc, needle) -> list[str]:
    """Dotted keys whose value still contains ``needle``, sorted.

    The final self-check of an apply (§6 criterion 3): after the rewrite, nothing
    may still name the old machine. It scans **every** string, including keys
    :func:`is_path_key` does not classify, because the assertion is about bytes
    the operator can grep, not about the keys this module knows.
    """
    text = str(needle or "").strip()
    if not text:
        return []
    key = os.path.normcase(text)
    hits: list[str] = []

    def scan(node, prefix):
        if isinstance(node, dict):
            for name in sorted(node):
                scan(node[name], f"{prefix}.{name}" if prefix else str(name))
        elif isinstance(node, list):
            for index, item in enumerate(node):
                scan(item, f"{prefix}[{index}]")
        elif isinstance(node, str) and key in os.path.normcase(node):
            hits.append(prefix)

    scan(doc, "")
    return hits


def _copy(node):
    if isinstance(node, dict):
        return {k: _copy(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_copy(v) for v in node]
    return node


def _assign(doc: dict, dotted: str, value) -> None:
    node = doc
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def remap_table(pairs) -> dict:
    """``["OLD=NEW", ...]`` -> ``{OLD: NEW}``; raises ``ValueError`` on a bad pair.

    A malformed pair is rejected rather than skipped: ``--remap D:/x`` silently
    doing nothing would leave the plan reporting "unresolved" for a path the
    operator believes they just mapped.
    """
    out: dict[str, str] = {}
    for raw in pairs or ():
        text = str(raw or "").strip()
        if not text:
            continue
        old, sep, new = text.partition("=")
        old, new = old.strip(), new.strip()
        if not sep or not old or not new:
            raise ValueError(f"--remap 需要 OLD=NEW 形式，实际 {text!r}")
        if not is_absolute(old) or not is_absolute(new):
            raise ValueError(f"--remap 两端都应是绝对路径，实际 {text!r}")
        out[old.replace("\\", "/").rstrip("/")] = new.replace("\\", "/").rstrip("/")
    return out


__all__ = ["CHANGED", "CHECKOUT_LAYOUT_PREFIX", "PATH_NAMES", "PATH_SUFFIXES",
           "is_path_key", "relative_to", "remap_table", "residual_hits",
           "rewrite_document", "rewrite_value", "walk"]
