"""Parse and verify a config package (schema v3, legacy v2, unknown) - V4 §5.7.

Pure-ish: reads the package body (already loaded in memory), never writes. v3 is
verified member-by-member (manifest fields, payload presence, sha256/bytes,
sensitive flags); v2 is checked for its shape and handed on to the strict
whitelist in the import planner.
"""
from __future__ import annotations

import base64
import json

from . import workbench_config_package as pkg
from .workbench_result import result

KNOWN_KINDS = {
    "agent", "engine", "allowlist", "allowlist_overlay", "overlay",
    "gh_projects", "model_profiles", "models", "roles", "workbench_ui",
    "ui", "rule", "auth",
}
KIND_ALIASES = {"overlay": "allowlist_overlay", "models": "model_profiles",
                "ui": "workbench_ui"}
REQUIRED_MEMBER = ("kind", "source_binding", "target_binding", "sensitive",
                   "sha256", "bytes")


def _budget_problem(body: dict) -> str:
    raw = pkg.canonical_bytes(body)
    if len(raw) > pkg.PACKAGE_MAX_BYTES:
        return (f"配置包 {len(raw)} 字节，超过总预算 {pkg.PACKAGE_MAX_BYTES}；"
                "请改用磁盘完整迁移包")
    members = body.get("members") if isinstance(body.get("members"), list) else []
    if len(members) > pkg.PACKAGE_MAX_MEMBERS:
        return f"成员 {len(members)} 个，超过上限 {pkg.PACKAGE_MAX_MEMBERS}"
    for member in members:
        if isinstance(member, dict) and \
                int(member.get("bytes") or 0) > pkg.PACKAGE_MAX_MEMBER_BYTES:
            return (f"成员 {member.get('kind')} 有 {member.get('bytes')} 字节，"
                    f"超过单成员上限 {pkg.PACKAGE_MAX_MEMBER_BYTES}")
    return ""


def _fail(code: str, errors, *, evidence=None):
    return result("config_import", ok=False, code=code,
                  evidence=evidence or {}, errors=list(errors or []))


def _kind(kind) -> str:
    key = str(kind or "").strip().lower()
    return KIND_ALIASES.get(key, key)


def _payload_for(member: dict, body: dict) -> tuple[object, bytes | None, str]:
    kind = _kind(member.get("kind"))
    key = str(member.get("payload_key") or "")
    if kind == "rule":
        layer = member.get("layer")
        name = member.get("name")
        if not layer or not name:
            if key.startswith("rules/"):
                parts = key.split("/", 2)
                if len(parts) == 3:
                    layer, name = parts[1], parts[2]
        text = (((body.get("rules") or {}).get(layer) or {}).get(name))
        if not isinstance(text, str):
            return None, None, f"成员 payload 缺失：{key or name or kind}"
        raw = text.encode("utf-8")
        return text, raw, ""
    if kind == "auth":
        rel = key or _auth_key(member.get("source_binding"))
        encoded = (body.get("auth") or {}).get(rel)
        if not isinstance(encoded, str):
            return None, None, f"auth 成员 payload 缺失：{rel}"
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            return None, None, f"{rel} 不是合法 base64：{exc}"
        return raw, raw, ""
    key = key or _doc_key(member.get("source_binding"))
    files = body.get("files")
    if not isinstance(files, dict) or key not in files:
        return None, None, f"成员 payload 缺失：{key or kind}"
    doc = files[key]
    raw = pkg.canonical_bytes(doc)
    return doc, raw, ""


def _auth_key(binding) -> str:
    parsed, _ = _parse(binding)
    if parsed and parsed.get("scheme") == "root":
        return parsed.get("rel", "")
    return str(binding or "")


def _doc_key(binding) -> str:
    parsed, _ = _parse(binding)
    if parsed and parsed.get("scheme") == "root":
        return parsed.get("rel", "")
    return str(binding or "")


def _parse(binding):
    from . import workbench_config_bindings as bindings
    return bindings.parse_binding(binding)


def _v3_members(body: dict) -> tuple[list, list, list]:
    from . import workbench_config_members as members_mod

    members = body.get("members")
    if not isinstance(members, list) or not members:
        return [], ["members[] 不能为空"], []
    errors: list[str] = []
    warnings: list[str] = []
    normalized: list[dict] = []
    seen_kinds: set = set()
    seen_targets: set = set()
    for index, raw in enumerate(members):
        if not isinstance(raw, dict):
            errors.append(f"members[{index}] 应是对象")
            continue
        missing = [key for key in REQUIRED_MEMBER if key not in raw]
        if missing:
            errors.append(f"members[{index}] 缺少字段 {missing}")
            continue
        kind = _kind(raw.get("kind"))
        if kind not in KNOWN_KINDS:
            errors.append(f"unknown_member: members[{index}] 未知成员种类 {raw.get('kind')!r}")
            continue
        if kind in seen_kinds and kind not in ("rule", "auth"):
            errors.append(f"forbidden_member: 重复成员 {kind}")
            continue
        seen_kinds.add(kind)
        for field in ("source_binding", "target_binding"):
            parsed, problem = _parse(raw.get(field))
            if problem or not parsed:
                errors.append(f"forbidden_member: members[{index}] {field} "
                              f"非法：{problem}")
                break
        else:
            parsed = None
        if not isinstance(raw.get("sensitive"), bool):
            errors.append(f"members[{index}] sensitive 应为布尔值")
            continue
        target = str(raw.get("target_binding") or "")
        if target and target in seen_targets:
            errors.append(f"forbidden_member: 重复目标绑定 {target}")
            continue
        if target:
            seen_targets.add(target)
        payload, payload_bytes, problem = _payload_for(raw, body)
        if problem:
            errors.append(problem)
            continue
        if payload_bytes is None:
            errors.append(f"members[{index}] payload 无法计算字节")
            continue
        if raw.get("bytes") != len(payload_bytes):
            errors.append(f"members[{index}] {kind} 字节数与 manifest 不符"
                          f"（包内 {len(payload_bytes)} / manifest {raw.get('bytes')}）")
            continue
        if raw.get("sha256") != pkg.digest(payload_bytes):
            errors.append(f"members[{index}] {kind} sha256 与内容不符")
            continue
        key = raw.get("payload_key") or ""
        layer, name = raw.get("layer"), raw.get("name")
        if kind == "rule" and (not layer or not name) and key.startswith("rules/"):
            parts = key.split("/", 2)
            if len(parts) == 3:
                layer, name = parts[1], parts[2]
        if kind == "rule" and layer not in ("repo", "project"):
            errors.append(f"forbidden_member: members[{index}] 规则层 {layer!r} "
                          "只允许 repo/project")
            continue
        if not key and kind == "auth":
            key = _auth_key(raw.get("source_binding"))
        elif not key and kind != "rule":
            key = _doc_key(raw.get("source_binding"))
        row = {"kind": kind, "source_binding": raw.get("source_binding"),
               "target_binding": raw.get("target_binding"),
               "sensitive": bool(raw.get("sensitive")),
               "payload": payload, "payload_bytes": payload_bytes,
               "payload_key": key, "layer": layer, "name": name,
               "sha256": raw.get("sha256"), "bytes": raw.get("bytes")}
        normalized.append(row)
    return normalized, errors, warnings


def parse_package(body: dict, *, root=None, phase: str = "preview") -> dict:
    """``{"ok": True, version, include_sensitive, members, deletions, body}`` or result."""
    from . import workbench_config_members as members_mod

    if not isinstance(body, dict):
        return _fail("bad_package", ["包应是 JSON 对象"])
    budget = _budget_problem(body)
    if budget:
        return _fail("package_budget_exceeded", [budget])
    explicit = body.get("schema_version")
    version = explicit
    if version is None:
        version = 2 if ("files" in body or "rules" in body or "auth" in body) else None
    if isinstance(version, bool) or not isinstance(version, int) or \
            version not in (2, 3):
        return _fail("unsupported_package_version",
                     [f"不支持的配置包 schema_version={version!r}；支持 3（当前）与 2（兼容）"])
    if version == 3 and body.get("package_kind") not in (None, "config"):
        return _fail("unsupported_package_version",
                     [f"package_kind={body.get('package_kind')!r} 不是 config 配置包"])
    deletions = body.get("deletions", [])
    if not isinstance(deletions, list) or not all(isinstance(x, str) for x in deletions):
        return _fail("bad_package", ["deletions 应是字符串列表"])
    if version == 3:
        if body.get("package_kind") != "config":
            return _fail("unsupported_package_version",
                         ["schema v3 配置包必须带 package_kind=config"])
        missing_top = [key for key in
                       ("members", "deletions", "include_sensitive", "created_at",
                        "code_commit", "format_revision") if key not in body]
        if missing_top:
            return _fail("invalid_package",
                         ["schema v3 配置包缺少顶层字段：" + "、".join(missing_top)])
        if not isinstance(body.get("format_revision"), int) or \
                isinstance(body.get("format_revision"), bool):
            return _fail("invalid_package", ["format_revision 应为整数"])
        if not isinstance(body.get("created_at"), str) or \
                not isinstance(body.get("code_commit"), str):
            return _fail("invalid_package",
                         ["created_at 与 code_commit 应为字符串"])
        members, errors, warnings = _v3_members(body)
        if errors:
            code = ("unknown_member" if any("unknown_member" in e for e in errors)
                    else "forbidden_member" if any("forbidden_member" in e for e in errors)
                    else "invalid_package")
            return _fail(code, errors)
        declared_docs = {m["payload_key"] for m in members
                         if m["kind"] not in ("auth", "rule")}
        declared_auth = {m["payload_key"] for m in members if m["kind"] == "auth"}
        declared_rules = {(m.get("layer"), m.get("name"))
                          for m in members if m["kind"] == "rule"}
        undeclared = []
        for key in (body.get("files") or {}):
            if str(key) not in declared_docs:
                undeclared.append(f"files.{key}")
        for key in (body.get("auth") or {}):
            if str(key) not in declared_auth:
                undeclared.append(f"auth.{key}")
        for layer, entries in (body.get("rules") or {}).items():
            if isinstance(entries, dict):
                for name in entries:
                    if (layer, name) not in declared_rules:
                        undeclared.append(f"rules.{layer}.{name}")
        if undeclared:
            return _fail("forbidden_member",
                         ["forbidden_member: 包内存在未在 manifest 登记的成员："
                          + "、".join(sorted(undeclared))])
        include_sensitive = body.get("include_sensitive")
        if not isinstance(include_sensitive, bool):
            return _fail("bad_package", ["include_sensitive 应为布尔值"])
        sensitive = any(m["sensitive"] or m["kind"] == "auth" for m in members)
        if sensitive and not include_sensitive:
            return _fail("forbidden_member",
                         ["敏感成员/凭据出现在 include_sensitive=false 的包中：拒绝"],
                         evidence={"sensitive": True})
        return {"ok": True, "version": 3, "legacy_explicit": False,
                "include_sensitive": include_sensitive,
                "members": members, "deletions": list(deletions),
                "warnings": warnings, "body": body, "package_hash": pkg.package_hash(body)}
    files = body.get("files") or {}
    rules = body.get("rules") or {}
    auth = body.get("auth") or {}
    if not isinstance(files, dict):
        return _fail("files_required", ["导入需要 files 对象：{相对路径: 文档}"])
    if not isinstance(rules, dict):
        return _fail("bad_rules", ["rules 应是对象"])
    if not isinstance(auth, dict):
        return _fail("bad_auth", ["auth 应是对象：{相对路径: base64 或正文}"])
    if not files and not auth and not rules:
        return _fail("files_required",
                     ["导入需要 files、auth 或 rules 之一"])
    return {"ok": True, "version": 2, "legacy_explicit": explicit == 2,
            "include_sensitive": False, "members": [],
            "deletions": list(deletions), "warnings": [],
            "body": body, "package_hash": pkg.package_hash(body),
            "files": files, "rules": rules, "auth": auth}


__all__ = ["KNOWN_KINDS", "KIND_ALIASES", "REQUIRED_MEMBER", "parse_package"]
