"""Per-project rules target relocation for migration plans (V4 §7.1)."""
from __future__ import annotations

import copy
import os
from pathlib import Path

from . import deployment_external_rewrite as external_rewrite


def _rules_targets(manifest: dict, projects: dict, dest: Path,
                   path_remaps: dict) -> dict:
    targets = {}
    for key in sorted(projects):
        source = str(projects[key].get("rules") or "").strip()
        moved = (external_rewrite.match_path(source, path_remaps, dest)
                 if source and path_remaps else "")
        targets[key] = Path(moved) if moved else Path(dest) / "projects" / key / "rules"
    return targets


def _set_rules_value(entry: dict, target: Path) -> bool:
    raw = entry.get("rules_root")
    if isinstance(raw, dict):
        if "path" not in raw:
            return False
        raw["path"] = str(target)
        return True
    if raw is None or not str(raw).strip():
        return False
    entry["rules_root"] = str(target)
    return True


def _apply_rules_targets(out: dict, originals: dict, projects: dict,
                         targets: dict, dest: Path, path_remaps: dict) -> None:
    for key, target in sorted(targets.items()):
        spec_key = f"projects/{key}/spec.json"
        spec = out["documents"].get(spec_key)
        if isinstance(spec, dict) and spec.get("rules_root") != str(target):
            spec["rules_root"] = str(target)
            out["touched"].add(spec_key)
            out["changes"].append({"key": f"projects.{key}.spec.rules_root",
                                   "before": None, "after": str(target),
                                   "rule": "binding", "file": spec_key})
    for logical, doc in out["documents"].items():
        if not (logical == "allowlist.json" or logical.endswith("/allowlist.json")):
            continue
        if not isinstance(doc, dict):
            continue
        orig = originals.get(logical) if isinstance(originals.get(logical), dict) else {}
        orig_projects = orig.get("projects") if isinstance(orig.get("projects"), dict) else {}
        entries = doc.get("projects") if isinstance(doc.get("projects"), dict) else {}
        for key, entry in sorted(entries.items()):
            target = targets.get(key)
            if target is None or not isinstance(entry, dict):
                continue
            orig_entry = orig_projects.get(key) if isinstance(orig_projects.get(key), dict) else {}
            raw_rules = orig_entry.get("rules_root")
            source_rules = str(raw_rules) if isinstance(raw_rules, str) else (
                str((raw_rules or {}).get("path") or "")
                if isinstance(raw_rules, dict) else "")
            project_rules = str(projects.get(key, {}).get("rules") or "")
            moved = bool(source_rules and path_remaps
                         and external_rewrite.match_path(source_rules, path_remaps, dest))
            matches = bool(source_rules and project_rules
                           and os.path.normcase(source_rules.replace("\\", "/"))
                           == os.path.normcase(project_rules.replace("\\", "/")))
            if not (moved or matches):
                continue
            before = copy.deepcopy(entry.get("rules_root"))
            if _set_rules_value(entry, target) and before != entry.get("rules_root"):
                out["touched"].add(logical)
                out["changes"].append({
                    "key": f"projects.{key}.rules_root", "before": before,
                    "after": entry.get("rules_root"), "rule": "override",
                    "file": logical})
                dotted = f"projects.{key}.rules_root"
                out["unresolved"][:] = [
                    row for row in out["unresolved"]
                    if str(row.get("key") or "") not in (dotted, f"{key}.rules_root")]


def _retarget_rule_rows(rows: list[dict], targets: dict, dest: Path) -> None:
    base = Path(dest).resolve()
    for row in rows:
        rel = row.get("package_rel") or ""
        if not rel.startswith("projects/"):
            continue
        parts = rel.split("/")
        if len(parts) < 4 or parts[2] != "rules":
            continue
        target = targets.get(parts[1])
        if target is None:
            continue
        final = Path(target) / "/".join(parts[3:])
        try:
            inner = final.resolve().relative_to(base).as_posix()
        except (ValueError, OSError):
            inner = None
        row["target_path"] = str(final)
        row["target_rel"] = inner
        row["label"] = inner if inner else f"external:rules/{parts[1]}"



__all__ = ["_apply_rules_targets", "_retarget_rule_rows", "_rules_targets"]
