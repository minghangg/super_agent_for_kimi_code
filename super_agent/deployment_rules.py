"""One project's rules and spec, staged for a migration package (P2-2).

Why this module exists
----------------------
A migration package is built project by project: the spec says *what* the
project is, and the project layer says *which rules it reads*. Copying the rules
is not a tree copy of the workbench -- ``rules_root`` may point anywhere,
including outside the workbench -- so the files a package carries must be named
by the project that declared them, and every one of them must be hashed into the
manifest or the package cannot be verified later.

What this module does *not* do
------------------------------
It writes one project directory and nothing else: no ``manifest.json``, no
runtime state, no global version. Those belong to the package writer that
assembles the projects, so a half-built package cannot claim to be a whole one.

A missing or unreadable ``rules_root`` is a ``ValueError``, never a project
staged without its rules: a package that silently drops the layer looks exactly
like a project that declared none.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import deployment_manifest, project_spec

#: The control file this module reads, at the workbench root.
ALLOWLIST_NAME = "allowlist.json"

#: The per-project file names inside ``<stage>/projects/<key>/``.
SPEC_NAME = "spec.json"
RULES_DIR = "rules"


def _load_allowlist(base: Path, doc: dict | None = None) -> dict:
    """The parsed allowlist document; every failure is a ``ValueError``."""
    if isinstance(doc, dict) and doc:
        return doc
    path = Path(base) / ALLOWLIST_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError(f"没有 {ALLOWLIST_NAME}：{base} 不是工作台根") from None
    except OSError as exc:
        raise ValueError(f"{path} 读不出：{type(exc).__name__}: {exc}") from None
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path} 不是 JSON：{exc}") from None
    if not isinstance(doc, dict):
        # ValueError, not TypeError: a caller reads this as "not an allowlist",
        # the same answer a malformed one gives.
        raise ValueError(f"{path} 顶层不是对象")  # noqa: TRY004
    return doc


def _project_key(key) -> str:
    """``key`` as one path segment, because it names a directory under ``stage``."""
    text = str(key).strip() if isinstance(key, (str, int, float)) else ""
    if not text or text in (".", "..") or any(ch in text for ch in "/\\:"):
        raise ValueError(f"项目键必须是单个路径段，实际 {key!r}")
    return text


def _walk(root: Path) -> list[Path]:
    """Every file under ``root``, sorted, with unreadable directories refused.

    ``Path.rglob`` swallows the ``OSError`` of a directory it cannot list, so an
    unreadable layer would stage as an empty one. ``os.scandir`` does not, which
    is why the walk is spelled out here.
    """
    found: list[Path] = []
    pending = [Path(root)]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for item in entries:
                    path = Path(item.path)
                    if item.is_dir(follow_symlinks=False):
                        pending.append(path)
                    elif item.is_file(follow_symlinks=True):
                        found.append(path)
                    else:
                        raise ValueError(f"rules_root 有不是文件的条目：{path}")
        except OSError as exc:
            raise ValueError(f"rules_root 读不出目录 {current}："
                             f"{type(exc).__name__}: {exc}") from None
    return sorted(found)


def _rules_payload(root: Path, key: str) -> list[tuple[str, bytes]]:
    """``(relative posix path, bytes)`` for the project layer, or ``ValueError``.

    All bytes are read before anything is written: a read that fails half way
    through must not leave a staged project that *looks* complete.
    """
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"项目 {key!r} 的 rules_root 不是已存在的目录：{root}")
    payload = []
    for path in _walk(root):
        rel = path.relative_to(root).as_posix()
        try:
            payload.append((rel, path.read_bytes()))
        except OSError as exc:
            raise ValueError(f"项目 {key!r} 的规则读不出：{rel}："
                             f"{type(exc).__name__}: {exc}") from None
    return payload


def _write(path: Path, data: bytes, *, label: str) -> None:
    """Write ``data`` at ``path``; an ``OSError`` becomes a ``ValueError``."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        raise ValueError(f"{label} 写不出：{path}：{type(exc).__name__}: {exc}") from None


def _entry(path: Path, rel: str) -> dict:
    """One manifest row, with the stat/hash failure named as ``ValueError``."""
    try:
        return deployment_manifest.entry(path, rel)
    except OSError as exc:
        raise ValueError(f"{rel} 登记不进 manifest：{type(exc).__name__}: {exc}") from None


def export_project(base: Path, stage: Path, key: str, *,
                   allowlist: dict | None = None) -> tuple[dict, list[dict]]:
    """Stage one project: ``spec.json`` plus its rules, and their manifest rows.

    Returns ``(spec.to_manifest(), entries)`` -- the manifest entry list covers
    every file this call wrote, in ``spec.json`` first, then rules sorted by
    relative path. Nothing else is written: no runtime state, no manifest.
    """
    base = Path(base)
    stage = Path(stage)
    key = _project_key(key)
    specs = project_spec.specs_from_allowlist(_load_allowlist(base, allowlist),
                                              workbench_root=base)
    spec = specs.get(key)
    if spec is None:
        raise ValueError(f"allowlist 里没有项目 {key!r}；现有 {sorted(specs)}")
    payload = (_rules_payload(spec.rules_root, key)
               if spec.rules_root is not None else [])

    project = stage / "projects" / key
    manifest = spec.to_manifest()
    spec_rel = f"projects/{key}/{SPEC_NAME}"
    spec_path = project / SPEC_NAME
    text = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    _write(spec_path, text.encode("utf-8"), label=f"项目 {key!r} 的 {SPEC_NAME}")
    entries = [_entry(spec_path, spec_rel)]

    for rel, data in payload:
        dest = project / RULES_DIR / rel
        entry_rel = f"projects/{key}/{RULES_DIR}/{rel}"
        _write(dest, data, label=f"项目 {key!r} 的规则 {rel}")
        entries.append(_entry(dest, entry_rel))
    return manifest, entries


__all__ = ["ALLOWLIST_NAME", "RULES_DIR", "SPEC_NAME", "export_project"]
