"""Path-field rewriting for config documents (allowlist cwd/rules_root etc.)."""
from __future__ import annotations

import copy
import os
from pathlib import Path

from .workbench_config_bindings import (
    REMAP_ALIASES,
    _anchor_value,
    resolve_binding,
)

AGENT_PATHS = (
    "paths.state_dir", "paths.engine_state_dir", "paths.project_env_dir",
    "paths.sessions_dir", "paths.trash_root", "legacy_state_dir",
    "agent.session_root", "github.allowlist_file", "github.projects_file",
    "github.fixture", "quota.config_file", "quota.cores_dir",
    "engine.model_profiles_path", "engine.workbench_root",
    "engine." "lwa_root",
    "models.profiles_file", "charter.root", "charter.baseline_root",
    "charter.supplement_root", "charter.repo_root", "charter.project_root",
    "charter.contract_file", "ctx_gate.sessions_file", "ctx_gate.ledger_file",
)
ENGINE_PATHS = (
    "state_dir", "legacy_state_dir", "paths.state_dir",
    "paths.engine_state_dir", "paths.project_env_dir", "paths.sessions_dir",
    "paths.trash_root", "engine.session_events_path",
    "engine.session_state_dir", "engine.project_allowlist",
    "engine.model_profiles_path", "engine.charter_root",
    "engine.session_console_path", "engine.workbench_root",
    "engine." "lwa_root", "github.projects_file", "github.allowlist_file",
    "github.fixture",
)


def declaration_value(path, root) -> str:
    """How a target path is written inside a document declaration."""
    target = Path(path).resolve()
    try:
        return target.relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(target)


def apply_path_remap(value: str, dotted: str, root, remap: dict) -> str:
    """A path value after explicit remaps (exact/prefix or field-suffix key)."""
    base = Path(root).resolve()
    text = str(value or "").strip()
    candidates = dict(remap or {})
    leaf = dotted.rsplit(".", 1)[-1]
    for key in (text, dotted, leaf):
        if key in candidates:
            return declaration_value(_anchor_value(candidates[key], base), base)
    for key, raw_target in candidates.items():
        if key in REMAP_ALIASES or key.startswith("external:"):
            continue
        old = str(key).replace("\\", "/").rstrip("/")
        probe = text.replace("\\", "/")
        if old and (probe == old or probe.startswith(old + "/")):
            return declaration_value(_anchor_value(raw_target, base), base)
    kind_keys = {
        "allowlist_file": ("allowlist",),
        "projects_file": ("gh_projects",),
        "profiles_file": ("model_profiles", "models", "model"),
        "model_profiles_path": ("model_profiles", "models", "model"),
    }.get(leaf, ())
    if Path(os.path.expanduser(text)).is_absolute():
        for key in kind_keys:
            if key in candidates:
                return declaration_value(_anchor_value(candidates[key], base), base)
    return ""


def _rewrite_value(value, dotted, *, root, doc, allowlist, remap, unresolved):
    text = str(value or "").strip()
    if not text:
        return value
    if text.startswith(("root://", "project://", "session://", "external:")):
        path, problem = resolve_binding(text, root=root, doc=doc,
                                        allowlist=allowlist, remap=remap)
        if path is None:
            unresolved.append({"field": dotted, "binding": text, "problem": problem})
            return value
        return declaration_value(path, root)
    mapped = apply_path_remap(text, dotted, root, remap)
    if mapped:
        return mapped
    if Path(os.path.expanduser(text)).is_absolute():
        candidate = Path(os.path.expanduser(text)).resolve()
        try:
            candidate.relative_to(Path(root).resolve())
            return candidate.relative_to(Path(root).resolve()).as_posix()
        except (ValueError, OSError):
            if candidate.exists():
                return text
            unresolved.append({"field": dotted, "value": text,
                               "problem": "根外绝对路径未 remap（缺 --remap 或改写键）"})
            return text
    return text


def _get_parent(doc: dict, dotted: str):
    node = doc
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _rewrite_doc_paths(kind: str, doc: dict, *, root, allowlist=None, remap=None,
                       unresolved=None, skip=()) -> dict:
    if not isinstance(doc, dict):
        return doc
    out = copy.deepcopy(doc)
    unresolved = unresolved if unresolved is not None else []
    fields = AGENT_PATHS if kind == "agent" else ENGINE_PATHS if kind == "engine" else ()
    for dotted in fields:
        if dotted in skip:
            continue
        parent_dotted, _, leaf = dotted.rpartition(".")
        parent = _get_parent(out, parent_dotted) if parent_dotted else out
        if isinstance(parent, dict) and leaf in parent and \
                isinstance(parent[leaf], str) and parent[leaf].strip():
            parent[leaf] = _rewrite_value(
                parent[leaf], dotted, root=root, doc=out, allowlist=allowlist,
                remap=remap, unresolved=unresolved)
    if kind == "agent":
        for map_key in ("charter.project_prefixes", "charter.map"):
            table = _get_parent(out, map_key)
            if isinstance(table, dict):
                for name, value in list(table.items()):
                    if isinstance(value, str):
                        table[name] = _rewrite_value(
                            value, f"{map_key}.{name}", root=root, doc=out,
                            allowlist=allowlist, remap=remap,
                            unresolved=unresolved)
    if kind == "allowlist":
        from .datasources import registry as data_registry

        projects = out.get("projects") if isinstance(out.get("projects"), dict) else {}
        for name, entry in projects.items():
            if not isinstance(entry, dict):
                continue
            for field in ("cwd", "rules_root"):
                if field not in entry:
                    continue
                dotted = f"projects.{name}.{field}"
                if field == "rules_root" and isinstance(entry[field], dict):
                    if isinstance(entry[field].get("path"), str):
                        entry[field]["path"] = _rewrite_value(
                            entry[field]["path"], dotted + ".path", root=root,
                            doc=out, allowlist=allowlist, remap=remap,
                            unresolved=unresolved)
                elif isinstance(entry[field], str):
                    entry[field] = _rewrite_value(
                        entry[field], dotted, root=root, doc=out,
                        allowlist=allowlist, remap=remap, unresolved=unresolved)
            source = entry.get("source")
            if isinstance(source, dict) and isinstance(source.get("options"), dict):
                provider = str(source.get("provider") or "github")
                path_keys = data_registry.path_options(provider)
                options = source["options"]
                for key in sorted(path_keys):
                    if isinstance(options.get(key), str):
                        options[key] = _rewrite_value(
                            options[key], f"projects.{name}.source.options.{key}",
                            root=root, doc=out, allowlist=allowlist, remap=remap,
                            unresolved=unresolved)
    return out


def rewrite_document_paths(kind: str, doc: dict, *, root, allowlist=None,
                           remap=None, skip=()) -> tuple[dict, list[dict]]:
    """``(rewritten_doc, unresolved_rows)`` for one document kind."""
    unresolved: list[dict] = []
    out = _rewrite_doc_paths(kind, doc, root=root, allowlist=allowlist,
                             remap=remap, unresolved=unresolved, skip=skip)
    return out, unresolved


__all__ = ["AGENT_PATHS", "ENGINE_PATHS", "apply_path_remap",
           "declaration_value", "rewrite_document_paths"]
