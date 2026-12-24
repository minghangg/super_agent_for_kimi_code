"""Role-table member validator extracted from workbench_config_members (V4 §5.1)."""
from __future__ import annotations

from . import role_config


def validate_roles(document, *, out, comment) -> dict:
    if not isinstance(document, dict):
        return out("roles", [f"顶层应是 JSON 对象，实际是 {type(document).__name__}"])
    errors = []
    warnings = []
    allowed_top = {"roles", "user_agent", "fixed_session_keys",
                   "fixed_session_prefixes", "schema_version"}
    unknown = sorted(str(k) for k in document
                     if not comment(k) and k not in allowed_top)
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
                       if not comment(k) and k not in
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
    return out("roles", errors, warnings)


