"""Legacy v2 package member classification (strict whitelist + ambiguity)."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from . import workbench_config_io as cfg_io
from . import workbench_config_rules as rules_mod
from .workbench_config_package_import import (
    _declared, _load_doc, _model_path, _refuse, _rel, _target_paths, _v3_members,
)
from .workbench_result import result

_FORBIDDEN_TOP = ("data", "state", "sessions", "backups", "trash")

def v2_classify(base, key, current_doc, incoming_agent, paths) -> tuple[str, str, str]:
    """``(kind, target_rel_or_label, error_code)`` for one legacy v2 file name."""
    text = str(key or "").replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    if not text:
        return "", "", "forbidden_member"
    first = text.split("/", 1)[0]
    if first in _FORBIDDEN_TOP:
        return "", text, "forbidden_member"
    if text.startswith("auth/") or "/auth/" in f"/{text}":
        return "auth", text, ""
    if text.startswith("/") or ".." in text.split("/") or Path(text).is_absolute():
        return "", text, "forbidden_member"
    target, problem = cfg_io.contained(base, text)
    if problem:
        return "", text, "forbidden_member"
    name = Path(text).name
    decl_docs = [current_doc] + ([incoming_agent] if isinstance(incoming_agent, dict) else [])
    for doc in decl_docs:
        if not isinstance(doc, dict):
            continue
        for kind, raw_key in (("allowlist", "github.allowlist_file"),
                              ("gh_projects", "github.projects_file")):
            node = doc.get("github") if isinstance(doc.get("github"), dict) else {}
            declared = _declared(node.get(raw_key), base)
            if declared and manifest_outside(base, declared) and \
                    declared.name == name:
                return kind, text, "legacy_external_ambiguous"
        model = _model_path(base, doc)
        if manifest_outside(base, model) and model.name == name:
            return "model_profiles", text, "legacy_external_ambiguous"
    for kind, path in paths.items():
        if path is None:
            continue
        rel = _rel(base, path)
        if kind == "engine" and rel is None and Path(path).name == name:
            return kind, text, "legacy_external_ambiguous"
        if kind == "roles" and rel is None and Path(path).name == name:
            return kind, text, "legacy_external_ambiguous"
        if rel == text:
            return kind, text, ""
        if kind == "gh_projects" and text in ("gh_projects.json", "config/gh_projects.json"):
            return kind, text, ""
        if kind in ("allowlist", "allowlist_overlay") and rel is None and \
                Path(path).name == name:
            return kind, text, "legacy_external_ambiguous"
    if name == "agent.json" and text != "config/agent.json":
        return "agent", text, "legacy_external_ambiguous" if "/" not in text else ""
    return "", text, "unknown_member"


def manifest_outside(base: Path, path: Path) -> bool:
    return _rel(base, path) is None


def v2_members(base, parsed, current_doc, incoming_agent, paths):
    files = parsed["files"]
    members = []
    unknown, forbidden, ambiguous = [], [], []
    for key, value in sorted(files.items()):
        kind, text, code = v2_classify(base, key, current_doc,
                                        incoming_agent, paths)
        if code == "legacy_external_ambiguous":
            ambiguous.append(f"{text}")
            continue
        if code == "forbidden_member":
            forbidden.append(f"{text}")
            continue
        if code == "unknown_member" or not kind:
            unknown.append(f"{text}")
            continue
        if kind == "auth":
            target, problem = cfg_io.contained(base, text)
            if problem or not cfg_io.under_auth(target):
                forbidden.append(f"{text}")
                continue
            raw = value
            if isinstance(raw, dict) and set(raw) == {"base64"}:
                raw = raw["base64"]
            try:
                if isinstance(raw, str):
                    content = base64.b64decode(raw, validate=True)
                else:
                    content = (json.dumps(raw, ensure_ascii=False, indent=2,
                                          sort_keys=True) + "\n").encode("utf-8")
            except (ValueError, TypeError) as exc:
                return [], _refuse(current_doc, "bad_auth",
                                   [f"{text} 不是合法 base64：{exc}"])
            members.append({"kind": "auth", "source_binding": "root://" + text,
                            "target_binding": "root://" + text, "sensitive": True,
                            "payload": content, "payload_bytes": content,
                            "payload_key": text, "target_path": target})
            continue
        if not isinstance(value, dict):
            return [], _refuse(current_doc, "bad_file", [f"{text} 应是 JSON 对象"])
        target, problem = cfg_io.contained(base, text)
        if problem or (target.exists() and target.is_dir()):
            forbidden.append(f"{text}")
            continue
        members.append({"kind": kind, "source_binding": "root://" + text,
                        "target_binding": "root://" + text, "sensitive": False,
                        "payload": value, "payload_key": text,
                        "v2_target_rel": text, "target_path": target})
    if ambiguous:
        return [], _refuse(current_doc, "legacy_external_ambiguous",
                           ["legacy_external_ambiguous: " + "、".join(ambiguous)
                            + "；请用新版重新导出为 schema v3"])
    if forbidden:
        return [], _refuse(current_doc, "forbidden_member",
                           ["forbidden_member: " + "、".join(forbidden)])
    if unknown:
        return [], _refuse(current_doc, "unknown_member",
                           ["unknown_member: " + "、".join(unknown)])
    rules_section = parsed.get("rules") or {}
    if rules_section:
        problem = rules_mod.import_problem(rules_section)
        if problem:
            return [], _refuse(current_doc, "bad_rules", [problem])
        for layer, entries in rules_section.items():
            if len(entries) > rules_mod.MAX_RULE_FILES:
                return [], _refuse(current_doc, "package_budget_exceeded",
                                   [f"{layer} 层 {len(entries)} 个规则文件超过上限 "
                                    f"{rules_mod.MAX_RULE_FILES}"])
            for name, text in entries.items():
                problem = rules_mod.leaf_problem(name)
                if problem:
                    return [], _refuse(current_doc, "bad_rule_file",
                                       [f"{layer}/{name}：{problem}"])
                if not isinstance(text, str):
                    return [], _refuse(current_doc, "bad_rule_file",
                                       [f"{layer}/{name} 正文应为字符串"])
                raw = text.encode("utf-8")
                if len(raw) > rules_mod.MAX_RULE_BYTES:
                    return [], _refuse(current_doc, "package_budget_exceeded",
                                       [f"{layer}/{name} 超过单文件上限 "
                                        f"{rules_mod.MAX_RULE_BYTES}"])
                members.append({"kind": "rule", "source_binding": "external:rules",
                                "target_binding": "external:rules",
                                "sensitive": False, "payload": text,
                                "payload_bytes": raw,
                                "payload_key": f"rules/{layer}/{name}",
                                "layer": layer, "name": name})
    auth_section = parsed.get("auth") or {}
    for name, value in sorted(auth_section.items()):
        target, problem = cfg_io.contained(base, str(name))
        if problem:
            return [], _refuse(current_doc, "bad_path",
                               [f"不接受 {name}：{problem}"])
        if not cfg_io.under_auth(target):
            return [], _refuse(current_doc, "bad_auth",
                               [f"auth 段只能放 auth/ 下的文件：{name}"])
        raw = value
        if isinstance(raw, dict) and set(raw) == {"base64"}:
            raw = raw["base64"]
        try:
            content = base64.b64decode(raw, validate=True) if isinstance(raw, str) \
                else (json.dumps(raw, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n").encode("utf-8")
        except (ValueError, TypeError) as exc:
            return [], _refuse(current_doc, "bad_auth",
                               [f"{name} 不是合法 base64：{exc}"])
        members.append({"kind": "auth", "source_binding": "root://" + str(name),
                        "target_binding": "root://" + str(name),
                        "sensitive": True, "payload": content,
                        "payload_bytes": content, "payload_key": str(name),
                        "target_path": target})
    return members, None



__all__ = ["manifest_outside", "v2_classify", "v2_members"]


def prepared_import(root, body: dict) -> dict:
    """Strict whitelist check used by the old ``prepare_import`` entry point."""
    from . import workbench_engine_config as engine_mod
    from .workbench_config_package_schema import parse_package

    base = Path(root).resolve()
    parsed = parse_package(body, root=base)
    if not parsed["ok"]:
        return result("config_import", ok=False, code=parsed["code"],
                      errors=parsed["errors"], evidence=parsed.get("evidence"))
    doc, _, _ = _load_doc(base / "config" / "agent.json")
    ctx = engine_mod.context(base)
    paths = _target_paths(base, doc, ctx)
    tracked, _, _ = _load_doc(paths["allowlist"])
    if parsed["version"] == 3:
        members, refusal = _v3_members(base, parsed, doc, tracked, paths, {})
    else:
        members, refusal = v2_members(base, parsed, doc, None, paths)
    if refusal is not None:
        return result("config_import", ok=False, code=refusal.get("code"),
                      errors=refusal.get("errors"),
                      evidence=refusal.get("evidence"))
    return result("config_import", evidence={
        "rows": [], "conflicts": 0, "members": len(members)})
