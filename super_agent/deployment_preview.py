"""``deployment preview``: what importing a P2-1 package would write (P2-2).

The package is verified before anything is read for planning.  Members are
resolved to their target paths — root-relative for packaged control/project
files, external targets for remapped out-of-root members — and every rewritten
document is materialised from the same plan the restore phase writes.  Conflicts
are never overwritten; unowned bindings refuse the whole package; the answer
never carries the auth payload body or an external target's absolute path.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import deployment_bindings as bindings
from . import deployment_manifest as manifest_mod
from . import deployment_paths as paths
from . import deployment_plan as planner
from .workbench_result import result

DOC_NAMES = planner.DOC_NAMES
CONTROL_PREFIX = "control/"


def preview(package, target, *, remaps=None, session_root="") -> dict:
    """Verify ``package``, then answer what writing it into ``target`` would do."""
    if not str(package or "").strip():
        return result("deployment_preview", ok=False, code="package_required",
                      errors=["deployment_preview 需要一个包目录：--package <path>"])
    if not str(target or "").strip():
        return result("deployment_preview", ok=False, code="target_required",
                      errors=["deployment_preview 需要目标根：--target <path>"])
    pkg, dest = Path(str(package)), Path(str(target))
    checked = manifest_mod.verify(pkg)
    if not checked["ok"]:
        return paths.verify_refusal(pkg, dest, checked)
    try:
        built = planner.compute(pkg, dest, remaps=remaps,
                                session_root=session_root)
    except ValueError as exc:
        return result("deployment_preview", ok=False, code="bad_remap",
                      errors=[str(exc)])
    manifest, rows = built["manifest"], built["rows"]
    docs = built["doc_out"]
    conflicts, identical = planner.compare(rows, built["planned"], dest)
    errors = [paths.error_line(row) if isinstance(row, dict) else str(row)
              for row in built["errors"]]
    errors.extend(_unresolved_errors(docs["unresolved"]))
    if conflicts:
        errors.append(f"目标根有 {len(conflicts)} 个同名不同内容的文件：不覆盖"
                      "（逐个列在 evidence.conflicts）")
    evidence = _evidence(pkg, dest, manifest, rows, docs, conflicts, identical,
                         built["path_targets"])
    evidence = _redact(evidence, rows, dest)
    ok = not errors
    return result("deployment_preview", ok=ok,
                  code="ok" if ok else _code(conflicts, docs, built["errors"]),
                  evidence=evidence, errors=errors, warnings=docs["warnings"])


def planned_bytes(package, target, *, remaps=None, session_root="") -> dict:
    """Compatibility view: rewritten document bytes keyed by target label."""
    return planner.planned_bytes(package, target, remaps=remaps,
                                 session_root=session_root)


def restore_plan(package, target, *, remaps=None, session_root="") -> dict:
    """Full internal plan for the write phase (rows, bytes, path targets)."""
    return planner.compute(package, target, remaps=remaps,
                           session_root=session_root)


def _code(conflicts, docs, raw_errors) -> str:
    lines = [row for row in raw_errors if not isinstance(row, dict)]
    if any("清单路径不安全" in str(line) for line in lines):
        return "path_escape"
    if docs["unresolved_required"]:
        return "unresolved_binding"
    if any(isinstance(row, dict) for row in raw_errors):
        return "unmaterialized"
    if conflicts:
        return "conflict"
    return "blocked"


def target_rel(rel: str) -> str:
    return paths.target_rel(rel)


def sha_bytes(raw: bytes) -> str:
    return planner.sha_bytes(raw)


def _unresolved_errors(rows: list[dict]) -> list[str]:
    out = []
    for row in rows:
        label = "必须绑定" if row.get("binding_required") else "无法绑定"
        out.append(f"{row['file']}:{row['key']}={row['value']}（{label}）")
    return out


def _redact(value, rows, dest: Path):
    """Replace external target absolute paths with their safe labels."""
    pairs = []
    for row in rows:
        if not row.get("extra"):
            continue
        target = str(row.get("target_path") or "")
        label = str(row.get("label") or "")
        if not target or not label or label.startswith(("external:",)):
            pairs.append((target, label))
        elif target:
            pairs.append((target, label))
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)

    def walk(node):
        if isinstance(node, str):
            text = node
            for path, label in pairs:
                if not path:
                    continue
                for variant in (path, path.replace("\\", "/"), path.replace("/", "\\")):
                    if variant and variant in text:
                        text = text.replace(variant, label)
            return text
        if isinstance(node, dict):
            return {key: walk(val) for key, val in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(value)


def _evidence(pkg: Path, dest: Path, manifest: dict, rows: list[dict],
              docs: dict, conflicts: list[dict], identical: list[str],
              path_targets: dict) -> dict:
    window = manifest.get("retention") or {}
    auth = manifest.get("auth") or {}
    external_rows = [{"kind": row.get("kind"), "binding": row.get("binding"),
                      "target": row.get("label")}
                     for row in rows if row.get("extra")]
    return {
        "package": str(pkg), "target": str(dest),
        "operation_id": manifest.get("operation_id"),
        "mode": docs["mode"],
        "retention": {key: window.get(key) for key in
                      ("history_days", "artifact_days", "measured_at",
                       "history_cutoff", "artifact_cutoff")},
        "files": len(rows),
        "projects": sorted(row.get("key") for row in manifest.get("projects") or []
                           if isinstance(row, dict)),
        "contains_credentials": bool(manifest.get("contains_credentials")),
        "auth_files": int(auth.get("files") or 0),
        "rewritten_files": sorted(docs["touched"]),
        "config_changes": docs["changes"],
        "unresolved": docs["unresolved"],
        "conflicts": conflicts,
        "identical": identical,
        "identical_count": len(identical),
        "external_members": external_rows,
        "path_targets": {key: value for key, value in path_targets.items()
                         if key in ("engine", "allowlist", "gh_projects",
                                    "model_profiles", "roles", "runtime_root")},
        "counts": manifest.get("counts") or {},
    }


__all__ = ["DOC_NAMES", "planned_bytes", "preview", "restore_plan",
           "sha_bytes", "target_rel"]
