"""Final stage of config-package import: writes, evidence and plan shape."""
from __future__ import annotations

import copy
from pathlib import Path

from . import workbench_config_bindings as bindings
from . import workbench_config_diff as diff
from . import workbench_config_merge as merge_mod
from . import workbench_config_package_docs as docs
from . import workbench_config_package_import as helper
from . import workbench_config_response as response
from . import workbench_config_write as writer
from .workbench_config_plan import NEEDS_RESTART, plan


def masked_rows(rows):
    return response.mask_rows(rows)


def _safe_rel(base: Path, target: Path) -> str:
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        return bindings.EXTERNAL_KINDS.get("auth", "external:auth")


def _doc_writes(S: dict) -> tuple[list, list]:
    base = S["base"]
    current, merged, incoming = S["current"], S["merged"], S["incoming"]
    by_kind, paths, del_rows = S["by_kind"], S["paths"], S["del_rows"]
    writes, evidence = [], []

    def add_doc_write(kind, current_doc, merged_doc, incoming_doc, target_path,
                      *, sensitive=False, rows=None, conflicts=None):
        if merged_doc == current_doc and kind not in by_kind:
            return
        item = helper._write_item(kind, Path(target_path), base, merged_doc)
        item["changed"] = merged_doc != current_doc
        before_rev = helper._raw_revision(Path(target_path))
        after_rev = helper._revision_bytes(writer.dumps(merged_doc))
        if rows is None:
            rows, conflicts = docs.member_rows(kind, current_doc, merged_doc,
                                               incoming_doc or {})
        ev = helper._member_evidence(
            kind, Path(target_path), base, rows, conflicts or [], current_doc,
            merged_doc, before_rev, after_rev, sensitive=sensitive,
            changed=item["changed"])
        ev["validation"] = {"ok": True, "errors": [], "warnings": []}
        evidence.append(ev)
        writes.append(item)

    specs = (
        ("agent", "agent", base / "config" / "agent.json", False),
        ("engine", "engine",
         (by_kind["engine"]["target_path"] if "engine" in by_kind
          else paths["engine"]), False),
        ("allowlist", "allowlist", S["allowlist_target"], False),
        ("gh_projects", "gh", S["gh_target"], False),
        ("model_profiles", "model", S["model_target"], False),
        ("roles", "roles", (by_kind["roles"]["target_path"]
                            if "roles" in by_kind else paths["roles"]), False),
    )
    for kind, key, target, sensitive in specs:
        if kind in by_kind or merged[key] != current[key]:
            rows = diff.between(current[key], merged[key]) + del_rows.get(key, [])
            conflicts = merge_mod.conflict_rows(current[key], incoming.get(key) or {})
            add_doc_write(kind, current[key], merged[key], incoming.get(key),
                          target, sensitive=sensitive, rows=rows,
                          conflicts=conflicts)
    if "allowlist_overlay" in by_kind or merged["overlay"] != current["overlay"]:
        over_target = by_kind.get("allowlist_overlay", {}).get(
            "target_path", paths["allowlist_overlay"])
        rows = diff.between(current["overlay"], merged["overlay"]) + \
            del_rows.get("overlay", [])
        add_doc_write("allowlist_overlay", current["overlay"], merged["overlay"],
                      incoming.get("overlay"), over_target, rows=rows,
                      conflicts=merge_mod.conflict_rows(
                          current["overlay"], incoming.get("overlay") or {}))
    if "workbench_ui" in by_kind or merged["ui"] != current["ui"]:
        add_doc_write("workbench_ui", current["ui"], merged["ui"],
                      incoming.get("ui"), paths["workbench_ui"],
                      sensitive=S["package_sensitive"], rows=S["ui_rows"],
                      conflicts=S["ui_conflicts"])
    return writes, evidence


def finalize(S: dict) -> dict:
    base, doc, body, parsed = S["base"], S["doc"], S["body"], S["parsed"]
    by_kind = S["by_kind"]
    writes, member_evidence = _doc_writes(S)
    eff_rows = diff.between(S["current_effective"], S["merged_effective"])
    eff_conflicts = merge_mod.conflict_rows(S["current_effective"],
                                            S["merged_effective"])
    per_layer: dict = {}
    for member in S["rules_members"]:
        layer = member.get("layer")
        per_layer[layer] = per_layer.get(layer, 0) + 1
    if any(count > 200 for count in per_layer.values()):
        return docs.refuse(doc, "package_budget_exceeded",
                           ["单层规则文件超过 200 个：拒绝生成配置包"])
    rule_writes, rule_rows, rule_errors = docs.rules_writes(
        base, S["merged"]["agent"], S["rules_members"])
    if rule_errors:
        code = "global_layer_refused" if any(e[0] == "global_layer_refused"
                                             for e in rule_errors) \
            else "bad_rule_file"
        return docs.refuse(doc, code, [e[1] for e in rule_errors])
    writes.extend(rule_writes)
    for row in rule_rows:
        member_evidence.append({
            "kind": "rule", "member": "rule", "target": row["path"],
            "target_binding": row["path"], "sensitive": False,
            "rows": [row], "conflicts": [],
            "revision_before": row["revision_before"],
            "revision_after": row["revision_after"],
            "changed": row["kind"] != "unchanged", "valid": True,
            "validation": {"ok": True, "errors": [], "warnings": []}})
    for item in S["auth_members"]:
        target = item.get("target_path")
        if target is None:
            return docs.refuse(doc, "forbidden_member",
                               ["forbidden_member: auth 目标未解析"])
        target_path = Path(target)
        before_rev = helper._raw_revision(target_path)
        existed = target_path.is_file()
        item_write = helper._write_item("auth", target_path, base, None,
                                        data=item["payload_bytes"])
        item_write["changed"] = True
        label = _safe_rel(base, target_path)
        writes.append(item_write)
        member_evidence.append({
            "kind": "auth", "member": "auth", "target": label,
            "target_binding": "root://" + label, "sensitive": True,
            "rows": [{"path": label, "kind": "changed" if existed else "added",
                      "before": "（敏感）" if existed else None,
                      "after": "（敏感）"}],
            "conflicts": [], "revision_before": before_rev,
            "revision_after": helper._revision_bytes(item["payload_bytes"]),
            "changed": True, "valid": True,
            "validation": {"ok": True, "errors": [], "warnings": []}})
    seen = {}
    for item in writes:
        key = str(Path(item["path"]).resolve())
        if key in seen:
            return docs.refuse(doc, "forbidden_member",
                               [f"forbidden_member: 同一目标被写两次 "
                                f"{item.get('rel')}"])
        seen[key] = item.get("kind")
    rules_files = [w for w in writes if w.get("kind") == "rule"]
    non_rules = [w for w in writes if w.get("kind") != "rule"]
    primary = None
    for wanted in ("agent", "allowlist", "engine", "workbench_ui",
                   "allowlist_overlay", "gh_projects", "model_profiles", "roles"):
        primary = next((w for w in non_rules if w.get("kind") == wanted), None)
        if primary:
            break
    merged = S["merged"]
    if primary is None:
        primary_target = base / "config" / "agent.json"
        primary_doc = merged["agent"]
        primary_label = "config/agent.json"
    else:
        primary_target = Path(primary["path"])
        primary_label = helper._safe_label(base, primary_target,
                                           primary["kind"])
        doc_map = {"agent": merged["agent"], "engine": merged["engine"],
                   "allowlist": merged["allowlist"],
                   "allowlist_overlay": merged["overlay"],
                   "gh_projects": merged["gh"], "model_profiles": merged["model"],
                   "roles": merged["roles"], "workbench_ui": merged["ui"]}
        primary_doc = doc_map.get(primary["kind"], merged["agent"])
    extra_files = []
    for item in non_rules:
        if primary is not None and item is primary:
            continue
        entry = {"rel": item["rel"], "path": item["path"],
                 "kind": item.get("kind"),
                 "sensitive": item.get("sensitive", False),
                 "changed": item.get("changed", True)}
        if "data" in item:
            entry["data"] = item["data"]
        else:
            entry["text"] = item["text"]
        extra_files.append(entry)
    options_for_hash = {"remap": {k: S["remap"][k] for k in sorted(S["remap"])},
                        "deletions": sorted(S["deletions"])}
    target_list = [(item.get("kind", ""), Path(item["path"])) for item in writes]
    for kind in docs.DIFF_KINDS:
        if kind in by_kind and by_kind[kind].get("target_path"):
            target_list.append((kind, Path(by_kind[kind]["target_path"])))
    if not target_list:
        target_list = [("agent", base / "config" / "agent.json")]
    digest = helper.plan_hash(helper._plan_hash_basis(
        base, body, parsed, options_for_hash, target_list))
    if body.get("plan_hash") and str(body.get("plan_hash")) != digest:
        return docs.refuse(doc, "plan_hash_mismatch",
                           ["plan_hash 不匹配：包/字段/remap/目标 revision 已变化，"
                            "请重新 preview"])
    conflict_rows = [c for ev in member_evidence
                     for c in ev.get("conflicts") or []]
    warnings: list[str] = []
    if conflict_rows:
        warnings.append(f"普通字段冲突 {len(conflict_rows)} 项：incoming 获胜"
                        "（diff 见 evidence.members）")
    if S["deletions"]:
        warnings.append("显式 deletions 已应用：" + "、".join(sorted(S["deletions"])))
    if eff_rows:
        warnings.append(f"allowlist 有效表变化 {len(eff_rows)} 行"
                        "（tracked/overlay 分别 diff，见 evidence.members）")
    if S["cred_changes"]:
        warnings.append("凭据指针发生变化（高风险）：" + "、".join(
            f"{r['project']}.{r['field']}" for r in S["cred_changes"])
            + "；apply 需 confirm_credential_change=true")
    if S["sensitive_overwrite"]:
        warnings.append("敏感包将覆盖目标已有 workbench_ui.password_hash："
                        "apply 需 confirm_sensitive_overwrite=true")
    if S["sensitive_clear"]:
        warnings.append("显式删除 target workbench_ui.password_hash：需敏感确认")
    if S["package_sensitive"]:
        warnings.append("敏感包：预览响应已掩码哈希/不含凭据正文；apply 需 "
                        "include_sensitive=true")
    if S["version"] == 2:
        warnings.append("旧版 schema v2 包：apply 需显式 allow_legacy_v2=true")
    if rules_files:
        warnings.append(f"包内规则 {len(rules_files)} 个文件随导入恢复（全局层不动）")
    redact_paths = []
    for item in writes:
        target_path = Path(item["path"]).resolve()
        try:
            target_path.relative_to(base.resolve())
        except (ValueError, OSError):
            redact_paths.append([str(target_path), item.get("rel") or "external:path"])
        row = item.get("rel")
        if row and not str(row).startswith(("config/", "engine.json", "allowlist",
                                            "repo/", "project/", "auth/")):
            redact_paths.append([str(target_path), str(row)])
    evidence = {
        "file": primary_label,
        "package_version": S["version"],
        "package_hash": parsed.get("package_hash", ""),
        "plan_hash": digest,
        "include_sensitive": bool(S["include_sensitive"]),
        "package_sensitive": bool(S["package_sensitive"]),
        "members": member_evidence,
        "diffs": {ev["kind"] if ev["kind"] not in ("rule", "auth")
                  else ev["target"]: ev["rows"] for ev in member_evidence},
        "effective_diff": response.mask_rows(eff_rows),
        "effective_conflicts": response.mask_rows(eff_conflicts),
        "conflicts": helper._mask_conflicts(conflict_rows[:40]),
        "conflict_count": len(conflict_rows),
        "deletions": list(S["deletions"]),
        "credential_changes": S["cred_changes"],
        "sensitive_overwrite": bool(S["sensitive_overwrite"]),
        "sensitive_clear": bool(S["sensitive_clear"]),
        "rule_files": len(rules_files),
        "auth_files": len(S["auth_members"]),
        "_redact_paths": redact_paths,
    }
    if extra_files:
        evidence["extra_files"] = extra_files
    if rules_files:
        evidence["rules_files"] = rules_files
    out_plan = plan(target=primary_label, document=primary_doc,
                    restart=NEEDS_RESTART, warnings=warnings, extra=evidence)
    out_plan["abs_target"] = str(primary_target)
    return out_plan


__all__ = ["finalize", "masked_rows"]
