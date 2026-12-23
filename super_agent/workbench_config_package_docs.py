"""Document-stage helpers for config-package import (declarations, writes)."""
from __future__ import annotations

import copy
from pathlib import Path

from . import allowlist as allow_mod
from . import workbench_config_diff as diff
from . import workbench_config_merge as merge_mod
from . import workbench_config_response as response
from . import workbench_config_rules as rules_mod
from . import workbench_config_write as writer
from . import workbench_config_bindings as bindings
from . import workbench_config_path_fields as path_fields
from . import workbench_config_package_import as helper
from .workbench_config_plan import NEEDS_RESTART, plan

DECL_SKIP_AGENT = frozenset({
    "github.allowlist_file", "github.projects_file",
    "engine.model_profiles_path", "models.profiles_file", "charter.root"})
DECL_SKIP_ENGINE = frozenset({
    "engine.model_profiles_path", "github.allowlist_file",
    "github.projects_file"})
DIFF_KINDS = ("agent", "engine", "allowlist", "allowlist_overlay",
               "gh_projects", "model_profiles", "roles", "workbench_ui")


def refuse(doc, code, errors, evidence=None):
    return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                code=code, errors=list(errors or []), extra=evidence or {})


def safe_decl(path: Path, base: Path) -> str:
    return path_fields.declaration_value(path, base)


def set_agent_decl(agent: dict, *, allowlist_target=None, gh_target=None,
                    model_target=None, base=None) -> dict:
    out = copy.deepcopy(agent)
    if allowlist_target is not None:
        github = out.get("github") if isinstance(out.get("github"), dict) else None
        current = str((github or {}).get("allowlist_file") or "")
        default_allow = (Path(base) / "allowlist.json").resolve()
        if not (Path(allowlist_target).resolve() == default_allow
                and current in ("", "allowlist.json")):
            out.setdefault("github", {})["allowlist_file"] = safe_decl(
                allowlist_target, base)
    if gh_target is not None:
        out.setdefault("github", {})["projects_file"] = safe_decl(
            gh_target, base)
    if model_target is not None:
        value = safe_decl(model_target, base)
        engine = out.get("engine") if isinstance(out.get("engine"), dict) else None
        models = out.get("models") if isinstance(out.get("models"), dict) else None
        if engine is not None and "model_profiles_path" in engine:
            engine["model_profiles_path"] = value
        if models is not None and "profiles_file" in models:
            models["profiles_file"] = value
        has_decl = (engine is not None and "model_profiles_path" in engine) or \
            (models is not None and "profiles_file" in models)
        if not has_decl and Path(model_target).resolve() != \
                (Path(base) / "config" / "model_profiles.json").resolve():
            out.setdefault("models", {})["profiles_file"] = value
    return out


def set_engine_decl(engine_doc: dict, *, allowlist_target=None, gh_target=None,
                     model_target=None, base=None) -> dict:
    out = copy.deepcopy(engine_doc)
    github = out.get("github") if isinstance(out.get("github"), dict) else None
    if allowlist_target is not None and github is not None and \
            "allowlist_file" in github:
        github["allowlist_file"] = safe_decl(allowlist_target, base)
    if gh_target is not None and github is not None and "projects_file" in github:
        github["projects_file"] = safe_decl(gh_target, base)
    if model_target is not None:
        section = out.get("engine") if isinstance(out.get("engine"), dict) else None
        if section is not None and "model_profiles_path" in section:
            section["model_profiles_path"] = safe_decl(model_target, base)
    return out


def effective(tracked: dict, overlay: dict):
    try:
        return allow_mod.validate(allow_mod.merge_overlay(tracked, overlay))
    except (ValueError, allow_mod.AllowlistError):
        return {}


def member_rows(kind, current, merged, incoming, sensitive=False):
    rows = diff.between(current or {}, merged or {})
    conflicts = merge_mod.conflict_rows(current or {}, incoming or {})
    if kind == "workbench_ui":
        rows = response.mask_rows(rows)
        conflicts = helper._mask_conflicts(merge_mod.conflict_rows(
            current or {}, incoming or {}))
    return rows, conflicts


def _escapes_root(base: Path, layer_root: Path, target: Path) -> bool:
    root = base.resolve()
    layer = Path(layer_root)
    try:
        layer.resolve().relative_to(root)
    except ValueError:
        try:
            layer.absolute().relative_to(root)
            return True
        except ValueError:
            return False
    return not target.resolve().is_relative_to(root)


def rules_writes(base, merged_agent, rule_members):
    roots = rules_mod.layer_roots(base, merged_agent)
    writes, rows, errors = [], [], []
    for member in sorted(rule_members, key=lambda m: (m.get("layer"), m.get("name"))):
        layer, name, text = member.get("layer"), member.get("name"), member["payload"]
        if layer not in roots or roots[layer] is None:
            errors.append(f"{layer} 层没有配置根（charter."
                          f"{'repo_root' if layer == 'repo' else 'project_root'}）："
                          "规则没有落点")
            continue
        root_dir = Path(roots[layer])
        target = root_dir / name
        if rules_mod.inside_global(target):
            return [], [], [("global_layer_refused",
                             f"{layer}/{name} 会写进本仓全局层 rules/")]
        forbidden = bindings.forbidden_target(base, target)
        if not forbidden and _escapes_root(base, root_dir, target):
            forbidden = "符号链接逃出工作台根"
        if forbidden:
            errors.append(f"forbidden_member: rules/{layer}/{name}：{forbidden}")
            continue
        before_rev = helper._raw_revision(target)
        try:
            current_text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            current_text = None
        changed = current_text != text
        item = helper._write_item("rule", target, base, text)
        item["rel"] = f"{layer}/{name}"
        item["changed"] = changed
        writes.append(item)
        rows.append({"path": f"rules/{layer}/{name}",
                     "kind": diff.ADDED if current_text is None
                     else diff.CHANGED if changed else "unchanged",
                     "before": current_text, "after": text,
                     "revision_before": before_rev,
                     "revision_after": helper._revision_bytes(text.encode("utf-8")),
                     "sensitive": False, "layer": layer, "name": name})
    return writes, rows, errors



__all__ = ["DECL_SKIP_AGENT", "DECL_SKIP_ENGINE", "DIFF_KINDS", "member_rows",
           "refuse", "rules_writes", "safe_decl", "set_agent_decl",
           "set_engine_decl", "effective"]
