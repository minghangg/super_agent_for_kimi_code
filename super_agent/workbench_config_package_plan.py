"""Orchestration for config-package import: merge, validate, bind and plan.

Stage 1 (this module): parse the package, validate members, merge documents,
apply §2.4 deletion/list semantics and build the state passed to finalize.
Stage 2 (:mod:`workbench_config_package_finalize`): writes, evidence and plan.
"""
from __future__ import annotations

import copy
from pathlib import Path

from . import allowlist as allow_mod
from . import workbench_config_bindings as bindings
from . import workbench_config_merge as merge_mod
from . import workbench_config_members as members_mod
from . import workbench_config_package_docs as docs
from . import workbench_config_package_finalize as finalize_mod
from . import workbench_config_package_import as helper
from . import workbench_config_package_legacy as legacy_import
from . import workbench_config_path_fields as path_fields
from . import workbench_engine_config as engine_mod
from .workbench_config_package_schema import parse_package


def config_import(root, doc: dict, body: dict) -> dict:
    base = Path(root).resolve()
    parsed = parse_package(body, root=base,
                           phase=str(body.get("_phase") or "preview"))
    if not parsed["ok"]:
        return docs.refuse(doc, parsed["code"], parsed["errors"],
                           parsed.get("evidence"))
    remap_raw = body.get("remap") if body.get("remap") is not None \
        else body.get("remaps")
    remap, problem = bindings.parse_remap(remap_raw)
    if problem:
        return docs.refuse(doc, "bad_remap", [problem])
    phase = str(body.get("_phase") or "preview")
    include_sensitive = (body.get("include_sensitive") is True
                         or body.get("_request_include_sensitive") is True)
    allow_legacy = body.get("allow_legacy_v2") is True
    confirm_cred = body.get("confirm_credential_change") is True
    confirm_overwrite = body.get("confirm_sensitive_overwrite") is True
    version = parsed["version"]
    ctx = engine_mod.current() or engine_mod.context(base)
    paths = helper._target_paths(base, doc, ctx)
    engine_member = next((m for m in parsed.get("members") or []
                          if m.get("kind") == "engine"), None)
    if engine_member:
        explicit = bindings.remap_for(
            remap, "engine", str(engine_member.get("target_binding") or ""))
        if explicit:
            paths["engine"] = bindings._anchor_value(explicit, base).resolve()
    S = {"base": base, "doc": doc, "body": body, "parsed": parsed,
         "phase": phase, "remap": remap, "version": version,
         "include_sensitive": include_sensitive, "allow_legacy": allow_legacy,
         "confirm_cred": confirm_cred, "confirm_overwrite": confirm_overwrite,
         "paths": paths, "by_kind": {}, "rules_members": [], "auth_members": []}
    current = S["current"] = {}
    current["agent"] = copy.deepcopy(doc or {})
    engine_path = paths["engine"]
    S["engine_path"] = engine_path
    for name, key in (("engine", "engine"), ("allowlist", "allowlist"),
                      ("overlay", "allowlist_overlay"),
                      ("gh", "gh_projects"), ("model", "model_profiles"),
                      ("roles", "roles"), ("ui", "workbench_ui")):
        data, _, load_problem = helper._load_doc(paths[key])
        if load_problem and key in ("workbench_ui", "engine"):
            return docs.refuse(doc, "target_unreadable", [load_problem])
        current[name] = data
    if version == 3:
        members, refusal = helper._v3_members(
            base, parsed, doc, current["allowlist"], paths, remap)
    else:
        incoming_agent = (parsed.get("files") or {}).get("config/agent.json")
        members, refusal = legacy_import.v2_members(
            base, parsed, current["agent"], incoming_agent, paths)
    if refusal is not None:
        return refusal
    if version == 2 and parsed.get("legacy_explicit") and phase == "apply" \
            and not allow_legacy:
        return docs.refuse(doc, "allow_legacy_v2_required",
                           ["旧版 schema v2 配置包 apply 需显式 allow_legacy_v2=true"
                            "（预览不需要）"])
    for item in members:
        kind = item["kind"]
        if kind == "rule":
            S["rules_members"].append(item)
        elif kind == "auth":
            S["auth_members"].append(item)
        else:
            if kind in S["by_kind"]:
                return docs.refuse(doc, "forbidden_member",
                                   [f"forbidden_member: 重复成员 {kind}"])
            S["by_kind"][kind] = item
    by_kind = S["by_kind"]
    package_sensitive = bool(S["auth_members"]) or any(
        m.get("sensitive") for m in members)
    if version == 3 and not parsed.get("include_sensitive") and package_sensitive:
        return docs.refuse(doc, "forbidden_member",
                           ["forbidden_member: 敏感成员出现在普通包中"])
    has_ui_hash = any(
        m["kind"] == "workbench_ui" and helper._ui_has_hash(m["payload"])
        for m in members)
    if version == 3 and has_ui_hash and not parsed.get("include_sensitive"):
        return docs.refuse(doc, "forbidden_member",
                           ["forbidden_member: 普通包不得携带 workbench_ui.password_hash"])
    if has_ui_hash:
        package_sensitive = True
    deletions = S["deletions"] = list(parsed.get("deletions") or [])
    if any("password_hash" in d for d in deletions):
        package_sensitive = True
    S["package_sensitive"] = package_sensitive

    errors: list[str] = []
    for kind, item in by_kind.items():
        if kind == "allowlist_overlay":
            continue
        result = members_mod.validate_config_member(kind, item["payload"])
        if not result["ok"]:
            errors.extend(f"invalid_member {kind}: {line}"
                          for line in result["errors"])
    for item in S["rules_members"]:
        result = members_mod.validate_config_member(
            "rule", item["payload"], name=item.get("name") or "")
        if not result["ok"]:
            errors.extend(f"invalid_member rule: {line}"
                          for line in result["errors"])
    if errors:
        return docs.refuse(doc, "invalid_member", errors)

    incoming = S["incoming"] = {
        "agent": by_kind.get("agent", {}).get("payload"),
        "engine": by_kind.get("engine", {}).get("payload"),
        "allowlist": by_kind.get("allowlist", {}).get("payload"),
        "overlay": by_kind.get("allowlist_overlay", {}).get("payload"),
        "gh": by_kind.get("gh_projects", {}).get("payload"),
        "model": by_kind.get("model_profiles", {}).get("payload"),
        "roles": by_kind.get("roles", {}).get("payload"),
        "ui": by_kind.get("workbench_ui", {}).get("payload"),
    }
    merged = S["merged"] = {}
    del_rows = S["del_rows"] = {}
    for name, kind in (("agent", "agent"), ("engine", "engine"),
                       ("allowlist", "allowlist"), ("overlay", "allowlist_overlay"),
                       ("gh", "gh_projects"), ("model", "model_profiles"),
                       ("roles", "roles"), ("ui", "workbench_ui")):
        inc = incoming[name]
        base_doc = merge_mod.merge_document(current[name], inc) \
            if inc is not None else copy.deepcopy(current[name])
        merged[name], del_rows[name] = merge_mod.apply_deletions(
            kind, base_doc, deletions)

    allowlist_item = by_kind.get("allowlist")
    allowlist_target = S["allowlist_target"] = (
        allowlist_item.get("target_path") if allowlist_item else paths["allowlist"])
    if "allowlist_overlay" in by_kind:
        over_item = by_kind["allowlist_overlay"]
        explicit_over = bindings.remap_for(
            remap, "allowlist_overlay", str(over_item.get("target_binding") or ""))
        if explicit_over:
            over_target = bindings._anchor_value(explicit_over, base).resolve()
        elif str(over_item.get("target_binding") or "").startswith("external:"):
            over_target, over_problem = bindings.resolve_binding(
                over_item["target_binding"], root=base, doc=merged["agent"],
                allowlist=merged["allowlist"], remap=remap,
                kind="allowlist_overlay")
            if over_target is None:
                return docs.refuse(doc, "unresolved_binding",
                                   [f"unresolved_binding: allowlist_overlay "
                                    f"{over_item['target_binding']}：{over_problem}"])
        else:
            over_target = allow_mod.overlay_path(allowlist_target)
        forbidden = bindings.forbidden_target(base, over_target)
        if forbidden:
            return docs.refuse(doc, "forbidden_member",
                               [f"forbidden_member: allowlist_overlay：{forbidden}"])
        by_kind["allowlist_overlay"]["target_path"] = over_target

    for kind, name in (("allowlist", "allowlist"), ("agent", "agent"),
                       ("engine", "engine")):
        skip = docs.DECL_SKIP_AGENT if name == "agent" else \
            docs.DECL_SKIP_ENGINE if name == "engine" else ()
        merged[name], unresolved = path_fields.rewrite_document_paths(
            kind, merged[name], root=base, allowlist=merged["allowlist"],
            remap=remap, skip=skip)
        if unresolved:
            return docs.refuse(doc, "unresolved_binding",
                               [f"unresolved_binding: {kind}.{r['field']}："
                                f"{r['problem']}" for r in unresolved],
                               {"unresolved_bindings": unresolved})
    allow_member = "allowlist" in by_kind or "allowlist_overlay" in by_kind
    current_allow_file = paths["allowlist"].is_file()
    if allow_member or current_allow_file:
        allow_result = members_mod.validate_config_member(
            "allowlist", merged["allowlist"], overlay=merged["overlay"])
        if not allow_result["ok"]:
            return docs.refuse(doc, "invalid_member",
                               [f"invalid_member allowlist: {line}"
                                for line in allow_result["errors"]])
    S["merged_effective"] = docs.effective(merged["allowlist"], merged["overlay"])
    S["current_effective"] = docs.effective(current["allowlist"],
                                            current["overlay"])

    gh_target = S["gh_target"] = (
        by_kind["gh_projects"]["target_path"] if "gh_projects" in by_kind
        else paths["gh_projects"])
    model_target = S["model_target"] = (
        by_kind["model_profiles"]["target_path"] if "model_profiles" in by_kind
        else paths["model_profiles"])
    agent_decl_changes = any(k in by_kind for k in
                             ("agent", "allowlist", "gh_projects", "model_profiles"))
    if agent_decl_changes or merged["agent"] != current["agent"]:
        has_gh = "gh_projects" in by_kind or (
            isinstance(merged["agent"].get("github"), dict)
            and "projects_file" in merged["agent"]["github"])
        has_model = "model_profiles" in by_kind or \
            "profiles_file" in (merged["agent"].get("models") or {}) or \
            "model_profiles_path" in (merged["agent"].get("engine") or {})
        merged["agent"] = docs.set_agent_decl(
            merged["agent"], allowlist_target=allowlist_target,
            gh_target=gh_target if has_gh else None,
            model_target=model_target if has_model else None, base=base)
    if "engine" in by_kind:
        merged["engine"] = docs.set_engine_decl(
            merged["engine"], allowlist_target=allowlist_target,
            gh_target=gh_target, model_target=model_target, base=base)

    if merged["gh"] or "gh_projects" in by_kind:
        conflict_repo = merge_mod.repo_conflicts(S["merged_effective"], merged["gh"])
        if conflict_repo:
            return docs.refuse(doc, "sources_disagree", conflict_repo)
        gh_validation = members_mod.validate_config_member(
            "gh_projects", merged["gh"], allowlist=S["merged_effective"])
        if not gh_validation["ok"]:
            return docs.refuse(doc, "invalid_member",
                               [f"invalid_member gh_projects: {line}"
                                for line in gh_validation["errors"]])
        from . import workbench_config_registry as registry
        target_gh = Path(gh_target).resolve() if "gh_projects" in by_kind else None
        for extra_path in registry.registration_paths(base, merged["agent"]):
            if target_gh is not None and extra_path.resolve() == target_gh:
                continue
            extra_doc, _, extra_problem = helper._load_doc(extra_path)
            if extra_problem:
                continue
            other_conflicts = merge_mod.repo_conflicts(
                S["merged_effective"], extra_doc)
            if other_conflicts:
                return docs.refuse(doc, "sources_disagree", other_conflicts)
    for name, kind in (("model", "model_profiles"), ("roles", "roles")):
        if name in ("model_profiles",) or kind in by_kind:
            pass
        if (kind in by_kind):
            result = members_mod.validate_config_member(kind, merged[name])
            if not result["ok"]:
                return docs.refuse(doc, "invalid_member",
                                   [f"invalid_member {kind}: {line}"
                                    for line in result["errors"]])

    old_hash = str(((current["ui"].get("workbench_ui") or {})
                    .get("password_hash") or ""))
    ui_rows, ui_conflicts = docs.member_rows(
        "workbench_ui", current["ui"], merged["ui"], incoming["ui"] or {})
    merged["ui"], ui_del_rows = merge_mod.apply_deletions(
        "workbench_ui", merged["ui"], deletions)
    S["ui_rows"] = finalize_mod.masked_rows(list(ui_rows) + list(ui_del_rows))
    S["ui_conflicts"] = ui_conflicts
    after_hash = str(((merged["ui"].get("workbench_ui") or {})
                      .get("password_hash") or ""))
    clear_hash = bool(old_hash) and "password_hash" not in (
        merged["ui"].get("workbench_ui") or {})
    overwrite_hash = bool(after_hash and old_hash and after_hash != old_hash)
    S["sensitive_clear"] = clear_hash
    S["sensitive_overwrite"] = overwrite_hash
    if "workbench_ui" in by_kind:
        ui_check = members_mod.validate_config_member("workbench_ui",
                                                       merged["ui"])
        if not ui_check["ok"]:
            return docs.refuse(doc, "invalid_member",
                               [f"invalid_member workbench_ui: {line}"
                                for line in ui_check["errors"]])
    for name, kind in (("agent", "agent"), ("engine", "engine")):
        if kind in by_kind or merged[name] != current[name]:
            check = members_mod.validate_config_member(kind, merged[name])
            if not check["ok"]:
                return docs.refuse(doc, "invalid_member",
                                   [f"invalid_member {kind}: {line}"
                                    for line in check["errors"]])
    cred_changes = merge_mod.credential_changes(
        S["current_effective"], S["merged_effective"])
    S["cred_changes"] = cred_changes
    if phase == "apply":
        if package_sensitive and not include_sensitive:
            return docs.refuse(doc, "sensitive_confirmation_required",
                               ["敏感配置包 apply 需显式 include_sensitive=true 确认"])
        if overwrite_hash and not confirm_overwrite:
            return docs.refuse(doc, "confirm_sensitive_overwrite_required",
                               ["覆盖目标已有 workbench_ui.password_hash 需显式 "
                                "confirm_sensitive_overwrite=true"])
        if cred_changes and not confirm_cred:
            return docs.refuse(doc, "confirm_credential_change_required",
                               ["凭据指针发生变化，apply 需显式 "
                                "confirm_credential_change=true：" +
                                "、".join(f"{r['project']}.{r['field']}"
                                        for r in cred_changes)])
        if clear_hash and not include_sensitive:
            return docs.refuse(doc, "sensitive_confirmation_required",
                               ["清除 workbench_ui.password_hash 需要敏感确认"])
    return finalize_mod.finalize(S)


__all__ = ["config_import"]
