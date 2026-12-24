"""Shared preview/restore planning for deployment migration packages (V4 §7.1).

Both :mod:`super_agent.deployment_preview` and
:mod:`super_agent.migration_restore` ask this module what a package would write:
every manifest member resolved to its target path, rewritten documents including
external members and declarations, and the bytes planned for each member.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import deployment_bindings as bindings
from . import deployment_external as external_mod
from . import deployment_external_rewrite as external_rewrite
from .deployment_rules_plan import _apply_rules_targets, _retarget_rule_rows, _rules_targets
from .deployment_targets import compare, path_targets, sha_bytes, verify_bytes
from . import deployment_manifest as manifest_mod
from . import deployment_paths as paths
from . import workbench_config_bindings as m2bindings
from .workbench_backup_create import sha256_file

DOC_NAMES = ("config/agent.json", "engine.json", "allowlist.json",
             "allowlist.local.json")


def read_doc(path: Path):
    if not Path(path).is_file():
        return None, ""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"读不出：{type(exc).__name__}: {exc}"
    return (data, "") if isinstance(data, dict) else (None, "顶层不是 JSON 对象")


def source_root(manifest: dict):
    raw = str(((manifest.get("source") or {}).get("workbench")) or "").strip()
    return Path(raw) if raw else None


def projects_section(manifest: dict, allowlist_doc: dict) -> dict:
    table = {row.get("key"): row for row in manifest.get("projects") or []
             if isinstance(row, dict)}
    entries = (allowlist_doc or {}).get("projects") if isinstance(
        allowlist_doc, dict) else {}
    entries = entries if isinstance(entries, dict) else {}
    out: dict[str, dict] = {}
    for key in sorted(k for k in table if k):
        row, entry = table[key], entries.get(key) or {}
        cwd = str(entry.get("cwd") or "") if isinstance(entry, dict) else ""
        out[key] = {"cwd": cwd, "rules": str(row.get("rules") or ""),
                    "runtime": str(row.get("runtime_root") or "")}
    return out


def session_root_value(docs: dict) -> str:
    for doc in (docs or {}).values():
        if not isinstance(doc, dict):
            continue
        for section, key in (("paths", "sessions_dir"), ("engine", "sessions_dir"),
                             ("sessions", "root"), ("session", "root")):
            value = (doc.get(section) or {}).get(key) if isinstance(
                doc.get(section), dict) else None
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _overrides(remaps, session_root_value, port_keys=()):
    overrides = {}
    for key, value in (remaps or {}).items():
        text = str(key or "").strip()
        target = str(value or "").strip()
        if not text or "." not in text:
            raise ValueError(f"--remap 需要 <key>.cwd=<目录> 形式，实际 {key!r}")
        if not target:
            raise ValueError(f"--remap {text} 的新目录为空")
        if text.lower().endswith(".port") or text.lower() == "port":
            continue
        overrides[text] = str(Path(target))
    if str(session_root_value or "").strip():
        overrides["sessions_dir"] = str(Path(str(session_root_value).strip()))
    return overrides


def _load_fixed_docs(pkg: Path, rows: list[dict]) -> tuple[dict, dict, list[str]]:
    docs, logical_rows, errors = {}, {}, []
    for rel in DOC_NAMES:
        row = next((item for item in rows
                    if item.get("fixed_doc") == "control/" + rel), None)
        if row is None:
            continue
        doc, problem = read_doc(pkg / row["package_rel"])
        if problem:
            errors.append(f"{rel} {problem}")
        elif doc is not None:
            docs[rel] = doc
            logical_rows[rel] = row
    return docs, logical_rows, errors


def split_inputs(remaps, session_root_value):
    member, path_remaps, overrides, ports = external_mod.split_remaps(remaps)
    if str(session_root_value or "").strip():
        overrides["sessions_dir"] = str(Path(str(session_root_value).strip()))
    return member, path_remaps, overrides, ports


def compute(package, target, *, remaps=None, session_root="") -> dict:
    """Resolve every manifest member and build the rewritten documents."""
    pkg, dest = Path(str(package)), Path(str(target))
    manifest = manifest_mod.read(pkg)
    member, path_remaps, overrides, ports = split_inputs(remaps, session_root)
    active_allow, _active_rel = external_mod.active_allowlist(pkg, manifest)
    fixed_docs, _fixed_rows, _errs = _load_fixed_docs(pkg, manifest.get("files") or [])
    agent_doc = fixed_docs.get("config/agent.json") or {}
    resolved = external_mod.resolve_rows(
        manifest, pkg, dest, agent_doc=agent_doc,
        allowlist_doc=active_allow, member_remap=member)
    rows, errors = resolved["rows"], list(resolved["errors"])
    unresolved = list(resolved["unresolved"])
    # Load every document that needs rewriting from its resolved row.
    docs: dict[str, dict] = {}
    logical_rows: dict[str, dict] = {}
    for rel in DOC_NAMES:
        row = next((item for item in rows if item.get("fixed_doc") == "control/" + rel),
                   None)
        if row is None:
            continue
        doc, problem = read_doc(pkg / row["package_rel"])
        if problem:
            errors.append(f"{rel} {problem}")
        elif doc is not None:
            docs[rel] = doc
            logical_rows[rel] = row
    for row in rows:
        if not (row.get("extra") and row.get("kind") in external_mod.REWRITE_DOC_KINDS):
            continue
        doc, problem = read_doc(pkg / row["package_rel"])
        if problem:
            errors.append(f"{row['package_rel']} {problem}")
            continue
        if doc is None:
            continue
        base = "engine.json" if row["kind"] == "engine" else "allowlist.json"
        logical = base if base not in docs else f"external/{base}"
        docs[logical] = doc
        logical_rows[logical] = row
    projects = projects_section(manifest, active_allow)
    originals = copy.deepcopy(docs)
    rules_targets = _rules_targets(manifest, projects, dest, path_remaps)
    effective_overrides = dict(overrides)
    if path_remaps:
        for key, info in sorted(projects.items()):
            moved = external_rewrite.match_path(str(info.get("cwd") or ""),
                                            path_remaps, dest)
            if moved:
                effective_overrides[f"{key}.cwd"] = moved
    session = session_root_value(docs)
    out = bindings.rewrite_package(
        docs, source_root=source_root(manifest), projects=projects,
        session_root=session, target_root=dest, root=dest,
        overrides=effective_overrides)
    out["errors"] = errors + list(out["errors"])
    specs = paths.plan_specs(pkg, projects, dest, read_doc, effective_overrides)
    out["errors"].extend(specs["errors"])
    out["documents"].update(specs["documents"])
    out["touched"].update(specs["documents"])
    _apply_rules_targets(out, originals, projects, rules_targets, dest,
                         path_remaps)
    _retarget_rule_rows(rows, rules_targets, dest)
    extra_targets = {row["kind"]: row for row in rows
                     if row.get("extra") and row.get("kind") in external_mod.KINDS}
    external_rewrite.apply_declarations(
        out["documents"], out["touched"], out["changes"], out["unresolved"],
        extra_targets, dest, {})
    external_rewrite.apply_path_remaps(
        out["documents"], out["touched"], out["changes"], out["unresolved"],
        path_remaps, dest, {})
    errors.extend(external_rewrite.apply_port_overrides(
        out["documents"], out["touched"], out["changes"], ports, {}))
    out["unresolved_required"] = [row for row in out["unresolved"]
                                  if row.get("binding_required")]
    target_meta: dict[str, dict] = {}
    for logical in out["documents"]:
        if logical in logical_rows:
            row = logical_rows[logical]
            target_meta[logical] = {
                "package_rel": row["package_rel"], "target_path": row["target_path"],
                "target_rel": row["target_rel"], "label": row["label"],
                "extra": bool(row.get("extra"))}
        else:
            rel = paths.target_rel("control/" + logical)
            target_meta[logical] = {
                "package_rel": logical, "target_path": str(dest / rel),
                "target_rel": rel, "label": rel, "extra": False}
    planned: dict[str, bytes] = {}
    for logical in sorted(out["touched"]):
        if logical not in out["documents"] or logical not in target_meta:
            continue
        raw = (json.dumps(out["documents"][logical], indent=2,
                          ensure_ascii=False) + "\n").encode("utf-8")
        planned[target_meta[logical]["package_rel"]] = raw
    out["target_meta"] = target_meta
    deduped, seen_lines = [], set()
    for line in out["errors"]:
        key = json.dumps(line, sort_keys=True, ensure_ascii=False) if isinstance(
            line, dict) else str(line)
        if key not in seen_lines:
            seen_lines.add(key)
            deduped.append(line)
    out["errors"] = deduped
    return {"package": pkg, "target": dest, "manifest": manifest, "rows": rows,
            "errors": out["errors"], "unresolved": unresolved, "doc_out": out,
            "planned": planned, "target_meta": target_meta,
            "path_targets": path_targets(rows, out["documents"], logical_rows, dest),
            "documents": out["documents"]}


def planned_bytes(package, target, *, remaps=None, session_root="") -> dict:
    """Compatibility view: ``key -> rewritten bytes`` for touched documents."""
    built = compute(package, target, remaps=remaps, session_root=session_root)
    out = {}
    for logical, meta in built["target_meta"].items():
        rel = meta["package_rel"]
        if rel in built["planned"]:
            out[meta["target_rel"] or meta["label"]] = built["planned"][rel]
    return out

__all__ = ["DOC_NAMES", "compare", "compute", "path_targets", "planned_bytes",
           "read_doc", "sha_bytes", "verify_bytes"]
