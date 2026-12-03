"""The rule layers as files: which roots, which names, which bytes (#179).

Why this module exists
----------------------
#179 asks the configuration centre to carry 角色规则 through export and import,
and that answer already has an owner: :mod:`super_agent.charters` decides which
directories are the **workbench** and **project** layers, and which session name
reads how many of them. What was missing is the narrower question a page asks --
「this directory holds which ``.md`` files, may this name be written there, and
what does that text say」 -- and it is asked by two callers (the export reads,
the import writes), which is the threshold ``worker.md`` §3.1.0 puts on a shared
module.

The **global** layer is deliberately absent from every function here. It ships
with this package and is updated by ``git pull``; an export that carried it, or
an import that wrote it, would leave one repository with two sources -- and 判据 2
of the issue is exactly「导入后 ``rules/charters/`` 的 git 状态干净」.

Relative declared values are anchored at the **workbench root being inspected**,
not at this process's configuration. That is the same rule
:func:`super_agent.workbench_ui_config.allowlist_path` documents: a page shows one
deployment's answer, and letting it depend on which deployment the server was
started from is how one root gets two answers.

Nothing here writes, and nothing here decides what a layer means.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

#: The two layers this page may carry. The global layer is not one of them.
LAYERS = ("repo", "project")

#: A rule file's name, flat: a leaf, no separators, no traversal. Written as an
#: allow list rather than a list of refused shapes, because this name reaches the
#: filesystem from a request body.
LEAF_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.md$")

#: Per-file and per-layer caps for an export. Generous for prose, small enough
#: that a directory of stray logs cannot be turned into a megabyte package by
#: naming them ``.md``.
MAX_RULE_BYTES = 512 * 1024
MAX_RULE_FILES = 200

#: This package's own global layer. A declared root pointing into it would make
#: an import dirty the checkout's git status (判据 2), so it is refused by name.
GLOBAL_RULES = Path(__file__).resolve().parents[1] / "rules"


def resolve(raw, root) -> Path | None:
    """A declared layer root, absolute; relative values anchor at the workbench root."""
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(os.path.expanduser(text))
    return path if path.is_absolute() else Path(root) / path


def layer_roots(root, doc: dict) -> dict[str, Path | None]:
    """``{layer: root}`` -- ``None`` where the deployment declared (or has) none.

    ``charter.repo_root`` falls back to the pre-existing ``charter.supplement_root``
    for the same directory, the default :func:`super_agent.charters.repo_root`
    also carries; spelling it here again would be a second reading of one key,
    so the fallback is copied from that docstring rather than invented.
    """
    charter = (doc or {}).get("charter") if isinstance(doc, dict) else None
    charter = charter if isinstance(charter, dict) else {}
    repo = charter.get("repo_root") or charter.get("supplement_root")
    return {"repo": resolve(repo, root),
            "project": resolve(charter.get("project_root"), root)}


def leaf_problem(name) -> str:
    """Why ``name`` may not be written as a rule file; ``""`` when it may."""
    text = str(name or "")
    if not text:
        return "文件名为空"
    if "/" in text or "\\" in text or ".." in text:
        return f"{text!r} 含路径分隔符或上跳：规则文件只写层根下的平铺 .md"
    if not LEAF_RE.match(text):
        return f"{text!r} 不是 <名字>.md"
    return ""


def files(layer_root) -> list[tuple[str, Path]]:
    """``(name, path)`` for every rule file directly under one layer root."""
    if layer_root is None:
        return []
    base = Path(layer_root)
    if not base.is_dir():
        return []
    return [(path.name, path) for path in sorted(base.glob("*.md")) if path.is_file()]


def read_layer(layer_root) -> tuple[dict, list[str]]:
    """``{name: text}`` for one layer, plus a sentence per file that was skipped.

    A skipped file is reported, never dropped quietly: an export that says
    「这里没有它」 and an export that failed to read it are different facts, and
    the second one must survive into the package's warnings.
    """
    out: dict = {}
    warnings: list[str] = []
    entries = files(layer_root)
    if len(entries) > MAX_RULE_FILES:
        warnings.append(f"{layer_root} 有 {len(entries)} 个 .md，只导出前 "
                        f"{MAX_RULE_FILES} 个")
        entries = entries[:MAX_RULE_FILES]
    for name, path in entries:
        try:
            size = path.stat().st_size
            if size > MAX_RULE_BYTES:
                warnings.append(f"{name} 有 {size} 字节，超过上限 {MAX_RULE_BYTES}，"
                                "未导出")
                continue
            out[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            warnings.append(f"{name} 读不出，未导出：{type(exc).__name__}: {exc}")
    return out, warnings


def export_rules(root, doc: dict) -> tuple[dict, list[str]]:
    """The ``rules`` section of an export: ``{layer: {name: text}}`` and warnings."""
    out: dict = {}
    warnings: list[str] = []
    for layer, path in layer_roots(root, doc).items():
        if path is None:
            warnings.append(f"{layer} 层未配置"
                            f"（charter.{'repo_root' if layer == 'repo' else 'project_root'}）"
                            "：导出里没有它")
            continue
        if not Path(path).is_dir():
            warnings.append(f"{layer} 层目录不存在：{path}（导出里没有它）")
            continue
        texts, notes = read_layer(path)
        out[layer] = texts
        warnings.extend(notes)
    return out, warnings


def import_problem(section) -> str:
    """Why an incoming ``rules`` section cannot be written at all; ``""`` when it can."""
    if not isinstance(section, dict) or not section:
        return "rules_import 需要 rules 对象：{\"repo\": {名字: 正文}, \"project\": {...}}"
    unknown = sorted(set(section) - set(LAYERS))
    if unknown:
        return (f"只导入 {'、'.join(LAYERS)} 两层；收到 {', '.join(unknown)}"
                "（全局层由 git 更新，不经这条路径）")
    for layer in section:
        if not isinstance(section[layer], dict):
            return f"{layer} 层应是对象 {{文件名: 正文}}"
    return ""


def import_writes(root, doc: dict, section: dict) -> tuple[list[dict], list[str]]:
    """The files an import would write, or the reasons it may not (判据 2).

    Every entry is checked before any is returned, so a plan either carries the
    whole change or carries none of it -- a half-validated list is how one file
    gets written while the next one is refused.
    """
    roots = layer_roots(root, doc)
    writes: list[dict] = []
    errors: list[str] = []
    for layer in LAYERS:
        entries = section.get(layer) or {}
        if not entries:
            continue
        base = roots.get(layer)
        if base is None:
            key = "repo_root" if layer == "repo" else "project_root"
            errors.append(f"{layer} 层没有配置根（charter.{key}）：先设根再导入，"
                          "否则这些文件没有落点")
            continue
        for name, text in sorted(entries.items()):
            problem = leaf_problem(name)
            if problem:
                errors.append(f"{layer}/{name}：{problem}")
                continue
            if not isinstance(text, str):
                errors.append(f"{layer}/{name}：正文应是字符串，实际是 "
                              f"{type(text).__name__}")
                continue
            target = Path(base) / name
            writes.append({"rel": f"{layer}/{name}", "path": str(target),
                           "text": text})
    return writes, errors


def inside_global(path) -> bool:
    """Whether ``path`` would land inside this package's global rule layer."""
    try:
        Path(path).resolve().relative_to(GLOBAL_RULES)
        return True
    except (ValueError, OSError):
        return False


__all__ = ["GLOBAL_RULES", "LAYERS", "LEAF_RE", "MAX_RULE_BYTES", "MAX_RULE_FILES",
           "export_rules", "files", "import_problem", "import_writes", "inside_global",
           "layer_roots", "leaf_problem", "read_layer", "resolve"]
