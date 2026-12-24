"""Target resolution, comparison and hashing for deployment plans."""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import workbench_runtime_paths as runtime_paths
from .workbench_backup_create import sha256_file


def path_targets(rows: list[dict], docs: dict, logical_rows: dict,
                 dest: Path) -> dict:
    """Actual target paths derived from the restored plan and documents."""
    by_kind = {row["kind"]: row for row in rows
               if row.get("extra") and row.get("kind")}
    fixed = {row.get("fixed_doc"): row for row in rows if row.get("fixed_doc")}

    def path_for(kind, fixed_name):
        row = by_kind.get(kind) or fixed.get("control/" + fixed_name)
        return row["target_path"] if row else str(dest / fixed_name)

    engine_path = path_for("engine", "engine.json")
    allow_row = logical_rows.get("allowlist.json")
    allowlist_path = (allow_row["target_path"] if allow_row is not None
                      else path_for("allowlist", "allowlist.json"))
    agent = docs.get("config/agent.json") if isinstance(
        docs.get("config/agent.json"), dict) else {}
    engine_doc = {}
    for key in ("engine.json", "external/engine.json"):
        if isinstance(docs.get(key), dict):
            engine_doc = docs[key]
            break
    runtime = runtime_paths.state_root(dest, agent, engine_doc=engine_doc)
    return {"engine": engine_path, "allowlist": allowlist_path,
            "gh_projects": path_for("gh_projects", "config/gh_projects.json"),
            "model_profiles": path_for("model_profiles",
                                       "config/model_profiles.json"),
            "roles": (by_kind["roles"]["target_path"] if "roles" in by_kind
                      else (fixed["control/config/roles.local.json"]["target_path"]
                            if "control/config/roles.local.json" in fixed else "")),
            "workbench_ui": path_for("workbench_ui", "config/workbench_ui.json"),
            "runtime_root": str(runtime)}


def compare(rows: list[dict], planned: dict, dest: Path) -> tuple[list[dict], list[str]]:
    conflicts: list[dict] = []
    identical: list[str] = []
    for row in rows:
        target = Path(row["target_path"])
        if target.is_dir():
            conflicts.append({"path": row["label"], "reason": "目标是目录，包里是文件"})
            continue
        if not target.is_file():
            continue
        want = (sha_bytes(planned[row["package_rel"]])
                if row["package_rel"] in planned else row["sha256"])
        got = sha256_file(target)
        if want == got:
            identical.append(row["label"])
        else:
            conflicts.append({"path": row["label"], "reason": "同名不同内容",
                              "package": want, "target": got})
    conflicts.sort(key=lambda item: item["path"])
    return conflicts, sorted(identical)


def verify_bytes(row: dict, planned: dict) -> str:
    return (sha_bytes(planned[row["package_rel"]])
            if row["package_rel"] in planned else row["sha256"])


def sha_bytes(raw: bytes) -> str:
    return "sha256:" + __import__("hashlib").sha256(raw).hexdigest()


__all__ = ["compare", "path_targets", "sha_bytes", "verify_bytes"]
