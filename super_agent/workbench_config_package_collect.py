"""Member collection for schema-v3 package export (files, rules, auth)."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from . import workbench_config_bindings as bindings
from . import workbench_config_rules as rules_mod
from .workbench_config_package import canonical_bytes, digest

def _read_doc(path: Path) -> tuple[dict | None, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{path.name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return None, f"{path.name} 顶层不是对象"
    return data, ""


def _member(kind: str, binding: str, payload, *, payload_key: str,
            sensitive: bool = False, payload_bytes: bytes | None = None,
            extra: dict | None = None) -> dict:
    if payload_bytes is None and kind == "rule":
        payload_bytes = str(payload).encode("utf-8")
    elif payload_bytes is None:
        payload_bytes = canonical_bytes(payload)
    item = {"kind": kind, "source_binding": binding, "target_binding": binding,
            "sensitive": bool(sensitive), "sha256": digest(payload_bytes),
            "bytes": len(payload_bytes), "payload_key": payload_key,
            "payload": payload}
    if extra:
        item.update(extra)
    return item


def _strip_ui_hash(doc: dict) -> tuple[dict, bool]:
    out = json.loads(json.dumps(doc))
    section = out.get("workbench_ui")
    if isinstance(section, dict) and "password_hash" in section:
        section.pop("password_hash", None)
        return out, True
    return out, False


def collect_docs(root: Path, doc: dict, *, include_sensitive: bool,
                  engine, env=None) -> tuple[list[dict], list[str], list[dict]]:
    from . import workbench_config_io as io_mod
    from . import workbench_config_projects as cfg_projects
    from . import workbench_config_registry as registry
    from . import workbench_config_table as cfg_table
    from . import workbench_engine_config as engine_mod
    from . import workbench_ui_auth as ui_auth
    from . import role_config

    members: list[dict] = []
    warnings: list[str] = []
    findings: list[dict] = []

    def add_doc(kind: str, path: Path, payload_doc: dict, *, sensitive=False):
        binding = bindings.binding_for_path(root, path, kind)
        members.append(_member(kind, binding, payload_doc,
                               payload_key=bindings.payload_key(binding),
                               sensitive=sensitive))

    agent_path = root / "config" / "agent.json"
    if agent_path.is_file():
        agent_doc, problem = _read_doc(agent_path)
        if problem:
            warnings.append(problem)
        else:
            redacted = io_mod._redact(agent_doc)
            add_doc("agent", agent_path, redacted)
            rule = io_mod.scan_text(json.dumps(redacted, ensure_ascii=False))
            if rule:
                findings.append({"file": "config/agent.json", "rule": rule})
    else:
        warnings.append("config/agent.json 不存在，导出里没有它")

    ctx = engine_mod.context(root, engine)
    engine_path = Path(str(ctx.get("abs_path") or ""))
    if engine_path.is_file():
        engine_doc, problem = _read_doc(engine_path)
        if problem:
            warnings.append(problem)
        else:
            redacted = io_mod._redact(engine_doc)
            add_doc("engine", engine_path, redacted)
    else:
        warnings.append("engine 配置不存在，导出里没有它")

    tracked_path = cfg_projects.allowlist_path(root, doc)
    if tracked_path.is_file():
        tracked_doc, problem = _read_doc(tracked_path)
        if problem:
            warnings.append(problem)
        else:
            add_doc("allowlist", tracked_path, tracked_doc)
            overlay_path = rules_allowlist_overlay(tracked_path)
            if overlay_path.is_file():
                over_doc, over_problem = _read_doc(overlay_path)
                if over_problem:
                    warnings.append(over_problem)
                else:
                    binding = bindings.binding_for_path(root, overlay_path,
                                                        "allowlist_overlay")
                    members.append(_member("allowlist_overlay", binding, over_doc,
                                           payload_key=bindings.payload_key(binding)))
    else:
        warnings.append("allowlist 不存在，导出里没有它")

    registrations = registry.registration_paths(root, doc, env=env)
    if registrations:
        gh_path = registrations[0]
        gh_doc, problem = _read_doc(gh_path)
        if problem:
            warnings.append(problem)
        else:
            add_doc("gh_projects", gh_path, gh_doc)
    profiles_path = cfg_table.profiles_path(root, doc)
    if profiles_path.is_file():
        prof_doc, problem = _read_doc(profiles_path)
        if problem:
            warnings.append(problem)
        else:
            add_doc("model_profiles", profiles_path, prof_doc)
    roles_path = role_config.table_path()
    if roles_path.is_file():
        roles_doc, problem = _read_doc(roles_path)
        if problem:
            warnings.append(problem)
        else:
            add_doc("roles", roles_path, roles_doc)

    ui_path = ui_auth.path(root)
    if ui_path.is_file():
        ui_doc, problem = _read_doc(ui_path)
        if problem:
            warnings.append(problem)
        else:
            has_hash = isinstance(ui_doc.get("workbench_ui"), dict) and \
                "password_hash" in ui_doc["workbench_ui"]
            if include_sensitive:
                add_doc("workbench_ui", ui_path, ui_doc, sensitive=has_hash)
            else:
                stripped, had = _strip_ui_hash(ui_doc)
                if had:
                    warnings.append("普通包不含 workbench_ui.password_hash（已剥离）")
                add_doc("workbench_ui", ui_path, stripped)
    else:
        warnings.append("config/workbench_ui.json 不存在，导出里没有它")
    return members, warnings, findings


def rules_allowlist_overlay(tracked_path):
    from . import allowlist
    return allowlist.overlay_path(tracked_path)


def collect_rules(root: Path, doc: dict) -> tuple[list[dict], dict, list[str], list[dict]]:
    from . import workbench_config_io as io_mod

    members: list[dict] = []
    section: dict = {}
    warnings: list[str] = []
    findings: list[dict] = []
    errors: list[str] = []
    for layer, base in rules_mod.layer_roots(root, doc).items():
        if base is None:
            warnings.append(f"{layer} 层未配置：导出里没有它")
            continue
        base = Path(base)
        if not base.is_dir():
            warnings.append(f"{layer} 层目录不存在：{base.name}")
            continue
        entries = sorted(base.glob("*.md"))
        if len(entries) > rules_mod.MAX_RULE_FILES:
            errors.append(f"{layer} 层有 {len(entries)} 个 .md，超过上限 "
                          f"{rules_mod.MAX_RULE_FILES}：拒绝生成配置包")
            continue
        layer_files: dict = {}
        for path in entries:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"{layer}/{path.name} 读不出：{exc}")
                continue
            raw = text.encode("utf-8")
            if len(raw) > rules_mod.MAX_RULE_BYTES:
                errors.append(f"{layer}/{path.name} 有 {len(raw)} 字节，超过上限 "
                              f"{rules_mod.MAX_RULE_BYTES}：拒绝生成配置包")
                continue
            layer_files[path.name] = text
            binding = bindings.binding_for_path(root, path, "rules")
            if not binding.startswith("root://"):
                binding = "external:rules"
            members.append(_member(
                "rule", binding, text,
                payload_key=f"rules/{layer}/{path.name}", payload_bytes=raw,
                extra={"layer": layer, "name": path.name}))
            rule = io_mod.scan_text(text)
            if rule:
                findings.append({"file": f"rules/{layer}/{path.name}", "rule": rule})
        section[layer] = layer_files
    if errors:
        return members, section, warnings + errors, findings
    return members, section, warnings, findings


def collect_auth(root: Path) -> tuple[list[dict], dict, list[str]]:
    base = root / "auth"
    members: list[dict] = []
    payload: dict = {}
    warnings: list[str] = []
    if not base.is_dir():
        return members, payload, warnings
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        try:
            raw = path.read_bytes()
        except OSError as exc:
            warnings.append(f"{rel} 读不出，未进包：{type(exc).__name__}: {exc}")
            continue
        payload[rel] = base64.b64encode(raw).decode("ascii")
        binding = "root://" + rel
        members.append(_member("auth", binding, raw, payload_key=rel,
                               sensitive=True, payload_bytes=raw))
    return members, payload, warnings



__all__ = ["collect_auth", "collect_docs", "collect_rules"]
