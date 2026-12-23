"""One validator per configuration-package member kind (V4 §5.1)."""
from __future__ import annotations

import re

KINDS = ("agent", "engine", "allowlist", "allowlist_overlay", "overlay",
         "gh_projects", "model_profiles", "roles", "workbench_ui", "rule")
DOC_KINDS = ("agent", "engine", "allowlist", "allowlist_overlay", "overlay",
             "gh_projects", "model_profiles", "roles", "workbench_ui")

_TOKEN_SHAPES = (re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,})"),
                 re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}"),
                 re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}"))
_MAX_POINTER = 512
_MARKERS = ("PRIVATE KEY", "\n", "\r")


class _Result(dict):
    def __bool__(self) -> bool:
        return bool(self.get("ok"))


def _out(kind: str, errors=None, warnings=None, normalized=None) -> dict:
    errs = list(errors or [])
    return _Result({"ok": not errs, "kind": kind,
                    "code": "ok" if not errs else "invalid_member",
                    "errors": errs, "warnings": list(warnings or []),
                    "normalized": normalized})


def _comment(key) -> bool:
    return str(key).startswith("_")


def _validate_agent(document) -> dict:
    from . import agent_config_validation as validation

    report = validation.validate(document, path="member:agent")
    warnings = list(report.get("warnings") or []) + [
        item["message"] for item in report.get("legacy") or []]
    return _out("agent", report.get("errors"), warnings)


def _validate_engine(document) -> dict:
    from . import config as config_mod
    from . import workbench_ui_legacy as legacy_mod

    if not isinstance(document, dict):
        return _out("engine", [f"顶层应是 JSON 对象，实际是 {type(document).__name__}"])
    merged = config_mod._deep_merge(config_mod.DEFAULTS, document)
    try:
        config_mod.validate(merged)
    except config_mod.ConfigError as exc:
        return _out("engine", [str(exc)])
    return _out("engine", warnings=legacy_mod.warnings_for_doc(document))


def _allowlist_shape_problem(tracked: dict) -> str:
    if not isinstance(tracked, dict):
        return f"顶层应是 JSON 对象，实际是 {type(tracked).__name__}"
    allowed = {"schema_version", "defaults", "projects"}
    unknown = sorted(str(k) for k in tracked if not _comment(k) and k not in allowed)
    if unknown:
        return f"未知配置键 {', '.join(unknown)}；该段允许：{', '.join(sorted(allowed))}"
    defaults = tracked.get("defaults")
    if isinstance(defaults, dict):
        extra = sorted(str(k) for k in defaults
                       if not _comment(k) and k not in ("mode", "creation_mode"))
        if extra:
            return f"defaults 未知配置键 {', '.join(extra)}"
    return ""


def _overlay_problem(overlay, tracked=None) -> str:
    if not isinstance(overlay, dict):
        return f"overlay 顶层应是 JSON 对象，实际是 {type(overlay).__name__}"
    from . import allowlist_validate as schema

    allowed_top = {"schema_version", "defaults", "projects"}
    unknown_top = sorted(str(k) for k in overlay
                         if not _comment(k) and k not in allowed_top)
    if unknown_top:
        return f"overlay 未知顶层键 {', '.join(unknown_top)}"
    defaults = overlay.get("defaults")
    if defaults is not None:
        if not isinstance(defaults, dict):
            return "overlay defaults 应是对象"
        extra = sorted(str(k) for k in defaults
                       if not _comment(k) and k != "mode")
        if extra:
            return f"overlay defaults 只允许 mode，多出 {extra}"
    projects = overlay.get("projects", {})
    if not isinstance(projects, dict):
        return "overlay projects 应是对象"
    tracked_projects = ((tracked or {}).get("projects") or {}) \
        if isinstance(tracked, dict) else None
    for name, raw in projects.items():
        if not isinstance(name, str) or not name.strip():
            return "overlay 项目名必须是非空字符串"
        if tracked_projects is not None and name not in tracked_projects:
            return f"overlay 不能引入新项目 {name!r}：只能覆盖 tracked 里已有的项目"
        if not isinstance(raw, dict):
            return f"overlay 项目 {name!r} 应是对象"
        extra = sorted(str(k) for k in raw
                       if not _comment(k) and k not in schema.OVERLAY_FIELDS)
        if extra:
            return (f"overlay 项目 {name!r} 越权字段 {extra}；只允许 "
                    f"{', '.join(schema.OVERLAY_FIELDS)}")
    return ""


def _validate_allowlist(document, *, overlay=None) -> dict:
    from . import allowlist as allow_mod, allowlist_validate as schema

    errors, normalized = [], None
    problem = _allowlist_shape_problem(document)
    if not problem:
        try:
            normalized = schema.validate(document)
        except (ValueError, schema.AllowlistError) as exc:
            problem = str(exc)
    if problem:
        errors.append(problem)
    if not problem:
        errors.extend(validate_allowlist_pointer_credentials(document))
    if overlay is not None:
        over_problem = _overlay_problem(overlay, document)
        if over_problem:
            errors.append(over_problem)
        elif not problem:
            try:
                merged = allow_mod.merge_overlay(document, overlay)
                schema.validate(merged)
            except (ValueError, schema.AllowlistError) as exc:
                errors.append(f"tracked+overlay 合并后校验未过：{exc}")
    return _out("allowlist", errors, normalized=normalized)


def _validate_overlay(document, *, tracked=None) -> dict:
    problem = _overlay_problem(document, tracked)
    if not problem and isinstance(tracked, dict):
        from . import allowlist as allow_mod, allowlist_validate as schema

        try:
            schema.validate(allow_mod.merge_overlay(tracked, document))
        except (ValueError, schema.AllowlistError) as exc:
            problem = f"tracked+overlay 合并后校验未过：{exc}"
    return _out("overlay", [problem] if problem else [])


def _validate_gh_projects(document, *, allowlist=None, root=None, agent=None,
                          env=None) -> dict:
    if not isinstance(document, dict):
        return _out("gh_projects", [f"顶层应是 JSON 对象，实际是 {type(document).__name__}"])
    unknown = sorted(str(k) for k in document
                     if not _comment(k) and k not in ("schema_version", "projects"))
    errors = []
    if unknown:
        errors.append(f"未知配置键 {', '.join(unknown)}；只接受 schema_version/projects")
    projects = document.get("projects")
    if not isinstance(projects, dict):
        errors.append("projects 应是对象（项目名 → owner/repo）")
    else:
        listed = ((allowlist or {}).get("projects") or {}) \
            if isinstance(allowlist, dict) else {}
        for name, repo in sorted(projects.items()):
            if not isinstance(name, str) or not name.strip():
                errors.append("项目名必须是非空字符串")
                continue
            if not isinstance(repo, str) or repo.count("/") != 1 or \
                    not all(part.strip() for part in repo.split("/")):
                errors.append(f"项目 {name!r}: repo 必须是 owner/repo，实际 {repo!r}")
                continue
            entry = listed.get(name)
            mine = str(entry.get("repo") or "") if isinstance(entry, dict) else ""
            if mine and mine.lower() != repo.lower():
                errors.append(
                    f"{name}：allowlist 写 {mine}，gh_projects 写 {repo}（同名 repo 冲突）")
    if root is not None:
        from . import workbench_config_merge as merge_mod
        errors.extend(merge_mod.repo_source_problems(root, allowlist, agent, env))
    return _out("gh_projects", errors)


def _validate_model_profiles(document) -> dict:
    from . import model_profile_table

    if not isinstance(document, dict):
        return _out("model_profiles", ["顶层应是 JSON 对象"])
    problem = model_profile_table.table_problem(document)
    return _out("model_profiles", [problem] if problem else [])


def _validate_roles(document) -> dict:
    from . import role_config

    if not isinstance(document, dict):
        return _out("roles", [f"顶层应是 JSON 对象，实际是 {type(document).__name__}"])
    errors = []
    warnings = []
    allowed_top = {"roles", "user_agent", "fixed_session_keys",
                   "fixed_session_prefixes", "schema_version"}
    unknown = sorted(str(k) for k in document
                     if not _comment(k) and k not in allowed_top)
    if unknown:
        errors.append(f"角色表未知顶层键 {', '.join(unknown)}")
    roles = document.get("roles")
    if roles is not None and not isinstance(roles, dict):
        errors.append("roles 应是对象（角色符号 → 配置）")
    roles = roles if isinstance(roles, dict) else {}
    seen_aliases: dict = {}
    for symbol, spec in sorted(roles.items()):
        sym = str(symbol).strip().lower()
        if sym not in role_config.BUILTIN_ROLES:
            errors.append(f"未知角色符号 {symbol!r}；允许："
                          + ", ".join(role_config.BUILTIN_ROLES))
            continue
        if not isinstance(spec, dict):
            errors.append(f"roles.{sym} 应是对象")
            continue
        extra = sorted(str(k) for k in spec
                       if not _comment(k) and k not in
                       ("aliases", "prefix", "delivery_prefix"))
        if extra:
            errors.append(f"roles.{sym} 未知字段 {extra}")
        aliases = spec.get("aliases")
        if aliases is not None:
            items = role_config._split_aliases(aliases)
            if not isinstance(aliases, (list, tuple, str)):
                errors.append(f"roles.{sym}.aliases 应是字符串或列表")
            for alias in items:
                if alias in role_config.BUILTIN_ROLES:
                    errors.append(f"roles.{sym}.aliases 不能占用内置角色名 {alias!r}")
                if alias in seen_aliases and seen_aliases[alias] != sym:
                    errors.append(f"别名 {alias!r} 同时属于 {seen_aliases[alias]} 与 {sym}")
                seen_aliases[alias] = sym
        if "prefix" in spec and not isinstance(spec["prefix"], str):
            errors.append(f"roles.{sym}.prefix 应为字符串")
        if "delivery_prefix" in spec and spec["delivery_prefix"] is not None \
                and not isinstance(spec["delivery_prefix"], str):
            errors.append(f"roles.{sym}.delivery_prefix 应为字符串或 null")
        if sym == role_config.SUPERVISOR and isinstance(spec.get("prefix"), str):
            prefix = spec["prefix"].strip()
            if prefix and prefix.lower() not in {
                    p.lower() for p in role_config.ACCEPT_PREFIXES}:
                warnings.append(
                    f"supervisor 前缀 {prefix!r} 不在接受集 "
                    f"{role_config.ACCEPT_PREFIXES} 内")
    for key in ("fixed_session_keys", "fixed_session_prefixes"):
        value = document.get(key)
        if value is not None and (not isinstance(value, list) or
                                  not all(isinstance(x, str) for x in value)):
            errors.append(f"{key} 应是字符串列表")
    if "user_agent" in document and not isinstance(document["user_agent"], str):
        errors.append("user_agent 应为字符串")
    version = document.get("schema_version")
    if version is not None and (isinstance(version, bool)
                                or not isinstance(version, int)):
        errors.append("schema_version 应为整数")
    return _out("roles", errors, warnings)


def _validate_workbench_ui(document) -> dict:
    from . import workbench_ui_auth

    problem = workbench_ui_auth.document_problem(document)
    return _out("workbench_ui", [problem] if problem else [])


def credential_pointer_problem(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        return "credential 必须是非空指针字符串"
    text = value.strip()
    if len(text) > _MAX_POINTER:
        return f"credential 长 {len(text)} 字符，超过 {_MAX_POINTER}：不是指针"
    for marker in _MARKERS:
        if marker in text:
            return f"credential 含 {marker!r}：这里只接受指针，不接受密钥正文"
    for pattern in _TOKEN_SHAPES:
        if pattern.search(text):
            return "credential 像密钥正文：这里只接受名字或文件路径指针"
    return ""


def _validate_rule(document, *, name="") -> dict:
    from . import workbench_config_rules as rules

    if name:
        problem = rules.leaf_problem(name)
        if problem:
            return _out("rule", [problem])
    if not isinstance(document, str):
        return _out("rule", [f"规则正文应是字符串，实际是 {type(document).__name__}"])
    if len(document.encode("utf-8")) > rules.MAX_RULE_BYTES:
        return _out("rule", [f"规则文件超过上限 {rules.MAX_RULE_BYTES} 字节"])
    return _out("rule")


def validate_config_member(kind: str, document, *, tracked=None, overlay=None,
                           allowlist=None, name: str = "", root=None,
                           doc=None, env=None) -> dict:
    """Validate one package member by kind; pure, never raises on bad input."""
    key = str(kind or "").strip().lower()
    if key == "agent":
        return _validate_agent(document)
    if key == "engine":
        return _validate_engine(document)
    if key == "allowlist":
        return _validate_allowlist(document, overlay=overlay)
    if key in ("overlay", "allowlist_overlay"):
        result = _validate_overlay(document, tracked=tracked)
        result["kind"] = key
        return result
    if key == "gh_projects":
        result = _validate_gh_projects(document, allowlist=allowlist, root=root,
                                       agent=doc if doc is not None else None,
                                       env=env)
        result["kind"] = key
        return result
    if key in ("model_profiles", "models"):
        result = _validate_model_profiles(document)
        result["kind"] = key
        return result
    if key == "roles":
        return _validate_roles(document)
    if key in ("workbench_ui", "ui"):
        result = _validate_workbench_ui(document)
        result["kind"] = key
        return result
    if key == "rule":
        return _validate_rule(document, name=name)
    return _out(key or "(empty)", [f"未知成员种类 {kind!r}"])


def validate_allowlist_pointer_credentials(document: dict) -> list[str]:
    """Reject key material pasted into any project's ``credential`` pointer."""
    out = []
    projects = document.get("projects") if isinstance(document, dict) else None
    for name, entry in (projects if isinstance(projects, dict) else {}).items():
        if isinstance(entry, dict) and "credential" in entry:
            problem = credential_pointer_problem(entry["credential"])
            if problem:
                out.append(f"项目 {name!r}: {problem}")
    return out


__all__ = ["DOC_KINDS", "KINDS", "credential_pointer_problem",
           "validate_allowlist_pointer_credentials", "validate_config_member"]
