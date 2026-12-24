"""Declaration/path/port rewriting for external configuration members (V4 §7.1)."""
from __future__ import annotations

import copy
import os
from pathlib import Path

from . import deployment_bindings as deployment_bindings
from . import workbench_config_bindings as bindings


def _diff_leaves(before, after, prefix=""):
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(set(before) | set(after))
        for key in keys:
            dotted = f"{prefix}.{key}" if prefix else str(key)
            yield from _diff_leaves(before.get(key), after.get(key), dotted)
        return
    if before != after:
        yield prefix, before, after


def _merge_change(changes: list, row: dict) -> None:
    for existing in changes:
        if existing.get("key") == row["key"] and existing.get("file") == row.get("file"):
            existing.update({k: v for k, v in row.items() if k != "rule"})
            if not existing.get("rule"):
                existing["rule"] = row.get("rule")
            return
    changes.append(row)


def apply_declarations(documents: dict, touched: set, changes: list,
                        unresolved: list, extra_targets: dict, dest: Path,
                        doc_rows: dict) -> None:
    """Point agent/engine declarations at remapped external member targets."""
    from . import workbench_config_package_docs as docs_mod

    allow = extra_targets.get("allowlist")
    gh = extra_targets.get("gh_projects")
    model = extra_targets.get("model_profiles")
    if not any((allow, gh, model)):
        return
    for logical in ("config/agent.json", "engine.json", "external/engine.json"):
        doc = documents.get(logical)
        if not isinstance(doc, dict):
            continue
        before = copy.deepcopy(doc)
        if logical == "config/agent.json":
            updated = docs_mod.set_agent_decl(
                doc, allowlist_target=allow["target_path"] if allow else None,
                gh_target=gh["target_path"] if gh else None,
                model_target=model["target_path"] if model else None, base=dest)
        else:
            updated = docs_mod.set_engine_decl(
                doc, allowlist_target=allow["target_path"] if allow else None,
                gh_target=gh["target_path"] if gh else None,
                model_target=model["target_path"] if model else None, base=dest)
        if updated == doc:
            continue
        documents[logical] = updated
        touched.add(logical)
        manifest_rel = doc_rows.get(logical, logical)
        for dotted, old, new in _diff_leaves(before, updated):
            _merge_change(changes, {"key": dotted, "before": old, "after": new,
                                    "rule": "declaration", "file": manifest_rel})
        leaf_keys = set()
        if allow:
            leaf_keys.add("allowlist_file")
        if gh:
            leaf_keys.add("projects_file")
        if model:
            leaf_keys.update({"profiles_file", "model_profiles_path"})
        unresolved[:] = [row for row in unresolved
                         if str(row.get("key") or "").rsplit(".", 1)[-1]
                         not in leaf_keys]


def match_path(value: str, path_remaps: dict, dest: Path) -> str:
    text = str(value or "").strip().replace("\\", "/").rstrip("/")
    if not text:
        return ""
    best_key, best_value = "", ""
    for raw_key, raw_value in (path_remaps or {}).items():
        key = str(raw_key or "").strip().replace("\\", "/").rstrip("/")
        if not key:
            continue
        if text == key or text.startswith(key + "/"):
            if len(key) > len(best_key):
                best_key, best_value = key, str(raw_value)
    if not best_key:
        return ""
    suffix = text[len(best_key):]
    base = Path(os.path.expanduser(best_value))
    target = base if base.is_absolute() else Path(dest) / base
    return str((Path(str(target)) / suffix.lstrip("/")).resolve())


def apply_path_remaps(documents: dict, touched: set, changes: list,
                      unresolved: list, path_remaps: dict, dest: Path,
                      doc_rows: dict) -> None:
    """Rewrite cwd/rules_root and declared source.options paths via remaps."""
    from .datasources import registry as data_registry

    for logical in sorted(documents):
        if not (logical == "allowlist.json" or logical.endswith("/allowlist.json")):
            continue
        doc = documents.get(logical)
        if not isinstance(doc, dict):
            continue
        projects = doc.get("projects") if isinstance(doc.get("projects"), dict) else {}
        manifest_rel = doc_rows.get(logical, logical)
        for name, entry in sorted(projects.items()):
            if not isinstance(entry, dict):
                continue
            for field in ("cwd", "rules_root"):
                if not path_remaps:
                    break
                raw = entry.get(field)
                nested = isinstance(raw, dict)
                value = raw.get("path") if nested else raw
                if not isinstance(value, str) or not value.strip():
                    continue
                new = match_path(value, path_remaps, dest)
                if not new:
                    continue
                if nested:
                    entry[field]["path"] = new
                else:
                    entry[field] = new
                touched.add(logical)
                dotted = f"projects.{name}.{field}"
                _merge_change(changes, {
                    "key": dotted, "before": value,
                    "after": new, "rule": "override", "file": manifest_rel})
                unresolved[:] = [
                    row for row in unresolved
                    if str(row.get("key") or "") not in (dotted, f"{name}.{field}")]
            source = entry.get("source")
            if not (isinstance(source, dict)
                    and isinstance(source.get("options"), dict)):
                continue
            provider = str(source.get("provider") or "github")
            options = source["options"]
            for opt_key in sorted(data_registry.path_options(provider)):
                value = options.get(opt_key)
                if not isinstance(value, str) or not value.strip():
                    continue
                new = match_path(value, path_remaps, dest)
                if new:
                    options[opt_key] = new
                    touched.add(logical)
                    _merge_change(changes, {
                        "key": f"projects.{name}.source.options.{opt_key}",
                        "before": value, "after": new, "rule": "override",
                        "file": manifest_rel})
                elif Path(os.path.expanduser(value)).is_absolute() \
                        and not _inside(Path(value), dest):
                    unresolved.append({
                        "file": manifest_rel,
                        "key": f"projects.{name}.source.options.{opt_key}",
                        "value": value, "binding_required": True,
                        "detail": "source.options 绝对路径未 remap"})


def apply_port_overrides(documents: dict, touched: set, changes: list,
                         port_overrides: dict, doc_rows: dict) -> list[str]:
    """Apply dotted port scopes (e.g. ``workbench_ui.port``) to engine docs."""
    from . import listener_config

    errors: list[str] = []
    if not port_overrides:
        return errors
    for dotted, raw in sorted(port_overrides.items()):
        try:
            value = int(str(raw).strip())
        except ValueError:
            errors.append(f"{dotted} 不是整数端口：{raw!r}")
            continue
        problem = listener_config.port_problem(dotted, value)
        if problem:
            errors.append(problem)
            continue
        applied = False
        for logical in sorted(documents):
            if logical not in ("engine.json", "external/engine.json"):
                continue
            doc = documents[logical]
            if not isinstance(doc, dict):
                continue
            node = doc
            parts = dotted.split(".")
            for part in parts[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = {}
                    node[part] = child
                node = child
            before = node.get(parts[-1])
            if before == value:
                applied = True
                continue
            node[parts[-1]] = value
            touched.add(logical)
            _merge_change(changes, {
                "key": dotted, "before": before, "after": value,
                "rule": "override", "file": doc_rows.get(logical, logical)})
            applied = True
        if not applied:
            errors.append(f"{dotted} 没有可写的 engine 配置文档")
    return errors


__all__ = ["apply_declarations", "apply_path_remaps", "apply_port_overrides", "match_path"]
