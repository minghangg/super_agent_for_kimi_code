"""Merge semantics for config-package import (V4 §2.4).

Objects merge recursively; a list or scalar provided by the package replaces
the target value wholesale; a key absent from the package keeps the target's
value; deletion happens only through ``deletions`` (dotted paths, optionally
prefixed ``kind:``). Also collects credential-pointer changes so the caller can
demand ``confirm_credential_change=true``.
"""
from __future__ import annotations

import copy

from . import workbench_config_diff as diff

KIND_DELETION_ALIASES = {
    "overlay": "allowlist_overlay",
    "allowlist_overlay": "allowlist_overlay",
    "models": "model_profiles",
    "model_profiles": "model_profiles",
    "ui": "workbench_ui",
}


def merge_document(current, incoming):
    """Recursive object merge; lists/scalars replace; missing keys keep current."""
    if isinstance(current, dict) and isinstance(incoming, dict):
        out = copy.deepcopy(current)
        for key, value in incoming.items():
            if key in out and isinstance(out[key], dict) and isinstance(value, dict):
                out[key] = merge_document(out[key], value)
            else:
                out[key] = copy.deepcopy(value)
        return out
    return copy.deepcopy(incoming)


def _split_deletion(item: str):
    text = str(item or "")
    if ":" in text:
        prefix, _, rest = text.partition(":")
        key = KIND_DELETION_ALIASES.get(prefix.strip().lower(), prefix.strip().lower())
        return key, rest.strip()
    return "", text.strip()


def _pop_path(doc: dict, dotted: str):
    parts = [part for part in str(dotted).split(".") if part]
    if not parts or not isinstance(doc, dict):
        return None, False
    node = doc
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return None, False
        node = node[part]
    if not isinstance(node, dict) or parts[-1] not in node:
        return None, False
    before = node.pop(parts[-1])
    return before, True


def apply_deletions(kind: str, doc: dict, deletions) -> tuple[dict, list[dict]]:
    """Apply deletion strings to ``doc``; returns ``(new_doc, removed_rows)``."""
    out = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    rows: list[dict] = []
    for item in deletions or []:
        target_kind, path = _split_deletion(item)
        if target_kind and target_kind != kind:
            continue
        before, removed = _pop_path(out, path)
        if removed:
            rows.append({"path": path, "kind": diff.REMOVED, "before": before,
                         "after": None})
    return out, rows


def conflict_rows(current: dict, incoming: dict) -> list[dict]:
    """Fields both sides define with different values (incoming wins in merge)."""
    before, after = diff.flatten(current or {}), diff.flatten(incoming or {})
    out = []
    for path in sorted(set(before) & set(after)):
        if before[path] != after[path]:
            out.append({"path": path, "current": before[path],
                        "incoming": after[path]})
    return out


def credential_changes(current: dict, merged: dict) -> list[dict]:
    """Project credential/goit pointer changes between two effective allowlists."""
    old = ((current or {}).get("projects") or {}) if isinstance(current, dict) else {}
    new = ((merged or {}).get("projects") or {}) if isinstance(merged, dict) else {}
    rows: list[dict] = []
    for name in sorted(set(old) & set(new)):
        one, other = old.get(name) or {}, new.get(name) or {}
        if not isinstance(one, dict) or not isinstance(other, dict):
            continue
        if (one.get("credential") or "") != (other.get("credential") or ""):
            rows.append({"project": name, "field": "credential",
                         "before": one.get("credential") or "",
                         "after": other.get("credential") or ""})
        old_git = (one.get("credentials") or {}).get("git") or {}
        new_git = (other.get("credentials") or {}).get("git") or {}
        if old_git != new_git:
            rows.append({"project": name, "field": "credentials.git",
                         "before": old_git, "after": new_git})
    return rows


def repo_source_problems(root, allowlist, agent, env=None) -> list[str]:
    """Cross-source repo check through ``registry.project_problems()``."""
    from . import workbench_config_registry as registry

    table = allowlist if isinstance(allowlist, dict) else {}
    doc = agent if isinstance(agent, dict) else {}
    return registry.project_problems(root, table, doc, env=env)


def repo_conflicts(table: dict, gh_projects: dict) -> list[str]:
    """Same project name with two different repositories between the two sources."""
    listed = ((table or {}).get("projects") or {}) if isinstance(table, dict) else {}
    registered = ((gh_projects or {}).get("projects") or {}) \
        if isinstance(gh_projects, dict) else {}
    problems: list[str] = []
    for name, repo in sorted(registered.items()):
        entry = listed.get(name)
        if not isinstance(entry, dict) or not isinstance(repo, str):
            continue
        mine = str(entry.get("repo") or "")
        if mine and repo and mine.lower() != repo.lower():
            problems.append(f"{name}：allowlist 写 {mine}，gh_projects 写 {repo}"
                            "（同名项目 repo 冲突，阻塞导入）")
    return problems


__all__ = ["apply_deletions", "conflict_rows", "credential_changes",
           "merge_document", "repo_conflicts", "repo_source_problems"]
