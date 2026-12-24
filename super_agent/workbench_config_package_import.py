"""Config-package import planner: whitelist, merge, bindings and multi-file plan.

Replaces the old primary-document-only import. Every member is validated by
:func:`workbench_config_member.validate_config_member`, merged with V4 §2.4
semantics, diffed independently, and written through one multi-file transaction.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path

from . import workbench_config_bindings as bindings
from . import workbench_config_diff as diff
from . import workbench_config_io as cfg_io
from . import workbench_config_merge as merge_mod
from . import workbench_config_members as members_mod
from . import workbench_config_plan as plan_mod
from . import workbench_config_response as response
from . import workbench_config_rules as rules_mod
from . import workbench_config_write as writer
from .workbench_config_plan import NEEDS_RESTART, plan
from .workbench_config_package_schema import parse_package

PLAN_PACKAGE_KEYS = frozenset({
    "schema_version", "package_kind", "format_revision", "created_at",
    "code_commit", "include_sensitive", "deletions", "members", "files",
    "rules", "auth", "readme",
})
PLAN_OPTION_KEYS = frozenset({
    "remap", "remaps", "allow_legacy_v2", "confirm_credential_change",
    "confirm_sensitive_overwrite", "overwrite_ui", "confirm",
})


def _refuse(doc: dict, code: str, errors, evidence=None) -> dict:
    return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                code=code, errors=list(errors or []), extra=evidence or {})


def _load_doc(path: Path) -> tuple[dict, bool, str]:
    if path is None or not Path(path).is_file():
        return {}, False, ""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, True, f"{Path(path).name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, True, f"{Path(path).name} 顶层不是对象"
    return data, True, ""


def _declared(raw, base: Path) -> Path | None:
    from . import config_paths
    text = config_paths.declared(raw)
    if not text:
        return None
    path = Path(text).expanduser()
    return path if path.is_absolute() else base / path


def _model_path(base: Path, doc: dict) -> Path:
    from . import workbench_config_table as table_mod
    return table_mod.profiles_path(base, doc)


def _gh_path(base: Path, doc: dict) -> Path:
    declared = _declared((doc.get("github") or {}).get("projects_file"), base) \
        if isinstance(doc, dict) else None
    if declared is not None:
        return declared
    from . import workbench_config_registry as registry
    existing = registry.registration_paths(base, doc)
    if existing:
        return existing[0]
    return base / "config" / "gh_projects.json"


def _rel(base: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _target_paths(base: Path, doc: dict, engine_ctx: dict) -> dict:
    from . import allowlist as allow_mod
    from . import role_config
    from . import workbench_ui_auth as ui_auth

    tracked = bindings._anchor_value(
        str(((doc.get("github") or {}).get("allowlist_file") or "")).strip(),
        base).resolve() if str((doc.get("github") or {}).get("allowlist_file")
                               or "").strip() else (base / "allowlist.json")
    engine_path = Path(str(engine_ctx.get("abs_path") or base / "engine.json"))
    return {"agent": base / "config" / "agent.json", "engine": engine_path,
            "allowlist": tracked,
            "allowlist_overlay": allow_mod.overlay_path(tracked),
            "gh_projects": _gh_path(base, doc),
            "model_profiles": _model_path(base, doc),
            "roles": role_config.table_path(),
            "workbench_ui": ui_auth.path(base)}


def _containment_problem(problem: str) -> bool:
    text = str(problem or "")
    return "逃出" in text or "非法" in text


def _v3_members(base, parsed, doc, current_tracked, paths, remap):
    members = []
    unresolved = []
    errors = []
    seen_targets: dict = {}
    for raw in parsed["members"]:
        kind = raw["kind"]
        item = dict(raw)
        if kind == "rule":
            problem = rules_mod.leaf_problem(item.get("name"))
            if problem:
                errors.append(f"rule {item.get('payload_key')}: {problem}")
                continue
            raw_bytes = item["payload_bytes"]
            if len(raw_bytes) > rules_mod.MAX_RULE_BYTES:
                return [], _refuse(doc, "package_budget_exceeded",
                                   [f"规则 {item.get('payload_key')} 超过上限"])
            members.append(item)
            continue
        if kind == "auth":
            binding = item["target_binding"]
            target, problem = bindings.resolve_binding(
                binding, root=base, remap=remap, kind="auth")
            if target is None:
                if _containment_problem(problem):
                    errors.append(f"forbidden_member: auth {binding}：{problem}")
                else:
                    unresolved.append({"kind": "auth", "binding": binding,
                                       "problem": problem})
                continue
            from . import workbench_external_proof as ext_proof

            if not cfg_io.under_auth(target) or not ext_proof.within_root(base, target):
                errors.append(f"forbidden_member: auth 目标必须位于 auth/ 下：{binding}")
                continue
            forbidden = bindings.forbidden_target(base, target)
            if forbidden:
                errors.append(f"forbidden_member: auth {binding}：{forbidden}")
                continue
            item["target_path"] = target
            key = str(target.resolve())
            if key in seen_targets:
                errors.append(f"forbidden_member: 重复成员目标 {binding}")
                continue
            seen_targets[key] = kind
            members.append(item)
            continue
        binding = str(item.get("target_binding") or item.get("source_binding"))
        if kind in ("agent", "workbench_ui"):
            target = base / ("config/agent.json" if kind == "agent"
                             else "config/workbench_ui.json")
        elif kind == "engine":
            current_engine = Path(paths["engine"]).resolve()
            explicit = bindings.remap_for(remap, "engine", binding)
            if explicit or current_engine != (base / "engine.json").resolve():
                target = current_engine
            else:
                target, problem = bindings.resolve_binding(
                    binding, root=base, doc=doc, allowlist=current_tracked,
                    remap=remap, kind=kind)
                if target is None:
                    if _containment_problem(problem):
                        errors.append(f"forbidden_member: engine {binding}：{problem}")
                    else:
                        unresolved.append({"kind": kind, "binding": binding,
                                           "problem": problem})
                    continue
        elif kind == "allowlist_overlay":
            explicit = bindings.remap_for(remap, "allowlist_overlay", binding)
            if explicit:
                target = bindings._anchor_value(explicit, base).resolve()
            else:
                target, problem = bindings.resolve_binding(
                    binding, root=base, doc=doc, allowlist=current_tracked,
                    remap=remap, kind=kind)
                if target is None:
                    if _containment_problem(problem):
                        errors.append(f"forbidden_member: {kind} {binding}：{problem}")
                    else:
                        unresolved.append({"kind": kind, "binding": binding,
                                           "problem": problem})
                    continue
        else:
            target, problem = bindings.resolve_binding(
                binding, root=base, doc=doc, allowlist=current_tracked,
                remap=remap, kind=kind)
            if target is None:
                if _containment_problem(problem):
                    errors.append(f"forbidden_member: {kind} {binding}：{problem}")
                else:
                    unresolved.append({"kind": kind, "binding": binding,
                                       "problem": problem})
                continue
        forbidden = bindings.forbidden_target(base, target)
        if forbidden:
            errors.append(f"forbidden_member: {kind} {binding}：{forbidden}")
            continue
        key = str(target.resolve())
        if key in seen_targets and kind not in ("rule", "auth"):
            errors.append(f"forbidden_member: 重复成员目标 {binding}")
            continue
        seen_targets[key] = kind
        item["target_path"] = target
        members.append(item)
    if unresolved:
        return [], _refuse(doc, "unresolved_binding",
                           [f"unresolved_binding: {row['kind']} {row['binding']}："
                            f"{row['problem']}" for row in unresolved],
                           {"unresolved_bindings": unresolved})
    if errors:
        return [], _refuse(doc, "forbidden_member", errors)
    return members, None


def _member_evidence(kind, target, root, rows, conflicts, current, merged,
                     before_rev, after_rev, sensitive=False, changed=True):
    label = bindings.binding_for_path(root, target, kind) \
        if not str(target).startswith(tuple(bindings.EXTERNAL_KINDS.values())) \
        else str(target)
    return {"kind": kind, "member": kind, "target": label,
            "target_binding": label, "sensitive": bool(sensitive),
            "rows": response.mask_rows(rows),
            "conflicts": _mask_conflicts(conflicts),
            "revision_before": before_rev, "revision_after": after_rev,
            "changed": bool(changed), "valid": True}


def _mask_conflicts(rows):
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("path") in response.MASKED_PATHS:
            out.append({**row, "current": response.MASK,
                        "incoming": response.MASK})
        else:
            out.append(row)
    return out


def _revision_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _raw_revision(path: Path) -> str:
    try:
        return _revision_bytes(Path(path).read_bytes())
    except OSError:
        return ""


def _write_item(kind, target: Path, root: Path, payload, *, data: bytes | None = None) -> dict:
    if data is not None or isinstance(payload, (bytes, bytearray)):
        content = bytes(data if data is not None else payload)
        item = {"rel": _safe_label(root, target, kind), "path": str(target),
                "data": content}
    elif kind == "rule":
        text = str(payload)
        item = {"rel": _safe_label(root, target, kind), "path": str(target),
                "text": text}
    else:
        item = {"rel": _safe_label(root, target, kind), "path": str(target),
                "text": writer.dumps(payload).decode("utf-8")}
    item["kind"] = kind
    item["sensitive"] = kind in ("auth",) or (kind == "workbench_ui" and _ui_has_hash(payload))
    return item


def _ui_has_hash(payload) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("workbench_ui"), dict) \
        and "password_hash" in payload["workbench_ui"]


def _safe_label(root: Path, target: Path, kind: str) -> str:
    try:
        return Path(target).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return bindings.EXTERNAL_KINDS.get(kind, f"external:{kind}")


def _plan_hash_basis(root, body: dict, parsed: dict, options: dict,
                     targets: list[tuple[str, Path]]) -> dict:
    package_part = {key: value for key, value in body.items()
                    if key in PLAN_PACKAGE_KEYS}
    fields = {}
    skip = {"confirm", "plan_hash", "_phase", "remap", "remaps",
            "include_sensitive", "allow_legacy_v2", "confirm_credential_change",
            "confirm_sensitive_overwrite"}
    for key, value in sorted(body.items()):
        if key in PLAN_PACKAGE_KEYS or key in skip or str(key).startswith("_"):
            continue
        fields[str(key)] = value
    options_norm = {key: options.get(key) for key in sorted(options)}
    target_rows = []
    for kind, path in sorted(targets, key=lambda pair: (pair[0], str(pair[1]))):
        target_rows.append({
            "kind": kind,
            "binding": bindings.binding_for_path(root, path, kind),
            "target": str(Path(path).resolve()),
            "revision_before": _raw_revision(path),
            "exists": Path(path).is_file(),
        })
    from . import workbench_config_package as pkg
    return {"operation": "config_import",
            "package_hash": pkg.package_hash(package_part) if package_part
            else parsed.get("package_hash", ""),
            "fields": fields, "options": options_norm,
            "targets": target_rows}


def plan_hash(basis: dict) -> str:
    raw = json.dumps(basis, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


__all__ = ["PLAN_OPTION_KEYS", "PLAN_PACKAGE_KEYS", "plan_hash"]
