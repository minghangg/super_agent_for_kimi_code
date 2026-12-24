"""External configuration members for full migration packages (V4 §7.1).

The existing exporter already carries root-internal config, engine, allowlist,
overlay and rules.  This module adds the declared external allowlist/overlay,
gh_projects, model profiles and roles table, reusing the existing bindings and path-field
rules so the package, preview and restore agree about where each member lands.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import deployment_bindings as deployment_bindings
from . import deployment_manifest as manifest_mod
from . import workbench_config_bindings as bindings
from .workbench_backup_paths import escape_reason, normalize

PACKAGE_DIR = "control/external"
KINDS = ("engine", "allowlist", "allowlist_overlay", "gh_projects",
         "model_profiles", "roles")
FIXED_DOC_KIND = {
    "control/config/agent.json": "agent",
    "control/engine.json": "engine",
    "control/allowlist.json": "allowlist",
    "control/allowlist.local.json": "allowlist_overlay",
}
REWRITE_DOC_KINDS = ("engine", "allowlist")


def package_rel(kind: str) -> str:
    return f"{PACKAGE_DIR}/{str(kind)}.json"


def _anchored(raw, base: Path) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(os.path.expanduser(text))
    return path if path.is_absolute() else Path(base) / path


def _inside(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _root_rel(path: Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


def _gh_path(root: Path, doc: dict) -> Path | None:
    declared = _anchored(((doc.get("github") or {}) if isinstance(doc, dict)
                          else {}).get("projects_file"), root)
    if declared is not None:
        return declared
    for candidate in (root / "gh_projects.json", root / "config" / "gh_projects.json"):
        if candidate.is_file():
            return candidate
    return None


def active_paths(root: Path, doc: dict, engine_ctx: dict, *, env=None) -> dict:
    """Resolve the effective path of every control member that may be external."""
    from . import allowlist as allow_mod
    from . import role_config
    from . import workbench_config_projects as projects
    from . import workbench_config_table as table

    base = Path(root)
    engine = Path(str((engine_ctx or {}).get("abs_path") or base / "engine.json"))
    allowlist = projects.allowlist_path(base, doc or {})
    gh = _gh_path(base, doc or {})
    roles = role_config.table_path(env)
    return {
        "engine": engine,
        "allowlist": allowlist,
        "allowlist_overlay": allow_mod.overlay_path(allowlist),
        "gh_projects": gh,
        "model_profiles": table.profiles_path(base, doc or {}),
        "roles": roles,
    }


def _default_paths(root: Path) -> dict:
    return {
        "engine": root / "engine.json",
        "allowlist": root / "allowlist.json",
        "allowlist_overlay": root / "allowlist.local.json",
        "gh_projects": {root / "gh_projects.json", root / "config" / "gh_projects.json"},
        "model_profiles": root / "config" / "model_profiles.json",
        "roles": root / "config" / "roles.local.json",
    }


def _same(left, right) -> bool:
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return str(left) == str(right)


def collect(root, doc: dict, engine_ctx: dict, control: list[str], *, env=None):
    """``(members, suppress, warnings)`` for external/extra config members."""
    base = Path(root).resolve()
    paths = active_paths(base, doc or {}, engine_ctx, env=env)
    defaults = _default_paths(base)
    suppress: set[str] = set()
    if not _same(paths["engine"], defaults["engine"]):
        suppress.add("engine.json")
    if not _same(paths["allowlist"], defaults["allowlist"]):
        suppress.update({"allowlist.json", "allowlist.local.json"})
    gh_defaults = defaults["gh_projects"]
    if paths["gh_projects"] is not None and not any(
            _same(paths["gh_projects"], item) for item in gh_defaults):
        suppress.update({"config/gh_projects.json", "gh_projects.json"})
    if not _same(paths["model_profiles"], defaults["model_profiles"]):
        suppress.add("config/model_profiles.json")
    if not _same(paths["roles"], defaults["roles"]):
        suppress.add("config/roles.local.json")
    included = set(control)
    members: list[dict] = []
    warnings: list[str] = []
    for kind in KINDS:
        source = paths.get(kind)
        if source is None:
            continue
        source = Path(source)
        if not source.is_file():
            continue
        rel = _root_rel(source, base)
        if rel and (rel in included or rel.startswith("config/")):
            continue
        if rel:
            binding = "root://" + rel
        else:
            binding = bindings.binding_for_path(base, source, kind)
        members.append({"kind": kind, "source": source, "package_rel": package_rel(kind),
                        "binding": binding, "root_rel": rel})
    return members, suppress, warnings


def stage_members(stage: Path, members: list[dict]) -> list[dict]:
    """Copy collected external members into the staging package; return rows."""
    stage = Path(stage)
    rows = []
    for item in members:
        rel = item["package_rel"]
        target = stage / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(item["source"]).read_bytes())
        row = manifest_mod.entry(target, rel)
        row["kind"] = item["kind"]
        row["binding"] = item["binding"]
        rows.append(row)
    return rows


def read_doc(pkg: Path, rel: str):
    """``(doc, problem)`` for one packaged JSON document."""
    path = Path(pkg) / rel
    if not path.is_file():
        return None, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"读不出：{type(exc).__name__}: {exc}"
    return (data, "") if isinstance(data, dict) else (None, "顶层不是 JSON 对象")


def doc_row(manifest: dict, kind: str) -> dict | None:
    """The manifest row for an external member of ``kind``, if packaged."""
    for row in manifest.get("files") or []:
        if row.get("kind") == kind and row.get("binding"):
            return row
    return None


def fixed_row(manifest: dict, fixed_rel: str) -> dict | None:
    target = "control/" + fixed_rel
    for row in manifest.get("files") or []:
        if normalize(row.get("path")) == target:
            return row
    return None


def active_allowlist(pkg: Path, manifest: dict) -> tuple[dict, str]:
    """``(doc, manifest_rel)`` for the allowlist a restore should use."""
    extra = doc_row(manifest, "allowlist")
    if extra is not None:
        doc, _ = read_doc(pkg, normalize(extra["path"]))
        if isinstance(doc, dict):
            return doc, normalize(extra["path"])
    fixed = fixed_row(manifest, "allowlist.json")
    if fixed is not None:
        doc, _ = read_doc(pkg, normalize(fixed["path"]))
        if isinstance(doc, dict):
            return doc, normalize(fixed["path"])
    return {}, ""


def split_remaps(remaps) -> tuple[dict, dict, dict, dict]:
    """Split remaps into ``(member, path, overrides, ports)``.

    ``member`` keys name external bindings (allowlist/roles/...), ``path`` keys
    are old absolute paths, ``overrides`` are dotted leaf overrides (``a.cwd``)
    and ``ports`` are dotted port adjustments (``workbench_ui.port``).  An
    invalid key still raises :class:`ValueError` instead of being dropped.
    """
    member: dict = {}
    path_map: dict = {}
    overrides: dict = {}
    ports: dict = {}
    for raw_key, raw_value in (remaps or {}).items():
        key, value = str(raw_key or "").strip(), str(raw_value or "").strip()
        if not key or not value:
            raise ValueError(f"--remap 两端不能为空：{raw_key!r}={raw_value!r}")
        low = key.lower()
        if key.startswith("external:") or low in bindings.REMAP_ALIASES:
            member[key] = value
            continue
        if any(sep in key for sep in ("/", "\\", ":")) or Path(key).is_absolute():
            path_map[key] = value
            continue
        if low == "port" or low.endswith(".port"):
            ports[key] = value
            continue
        if "." in key:
            overrides[key] = str(Path(value))
            continue
        raise ValueError(
            f"--remap 需要 <key>.cwd=<目录> 或成员 kind=路径 形式，实际 {key!r}")
    return member, path_map, overrides, ports


def _target_label(binding: str, rel: str, kind: str) -> str:
    if rel:
        return rel
    if binding.startswith("external:"):
        return binding
    return f"external:{kind}"


def resolve_rows(manifest: dict, pkg: Path, dest: Path, *, agent_doc: dict,
                 allowlist_doc: dict, member_remap: dict) -> dict:
    """Resolve every manifest member to its actual target path.

    Returns ``rows`` (every safe member), ``errors`` (unsafe/duplicate paths),
    ``unresolved`` (missing member remaps) and ``duplicate`` messages.
    """
    rows: list[dict] = []
    errors: list[str] = []
    unresolved: list[dict] = []
    seen: dict[str, str] = {}
    for raw in manifest.get("files") or []:
        rel = normalize(raw.get("path"))
        reason = escape_reason(rel)
        if reason:
            errors.append(f"清单路径不安全：{rel}（{reason}）")
            continue
        kind = str(raw.get("kind") or "")
        binding = str(raw.get("binding") or "")
        if kind and binding:
            path, problem = bindings.resolve_binding(
                binding, root=dest, doc=agent_doc, allowlist=allowlist_doc,
                remap=member_remap, kind=kind)
            if path is None:
                if "未解析的外部绑定" in problem:
                    unresolved.append({
                        "file": rel, "key": f"{kind}.target_binding",
                        "value": binding, "binding_required": True,
                        "detail": problem})
                else:
                    errors.append(f"{rel}: {problem}")
                continue
            target_path = Path(path)
            inside = _inside(target_path, dest)
            target_rel = _root_rel(target_path, dest) if inside else None
            label = _target_label(binding, target_rel or "", kind)
            row = {"package_rel": rel, "manifest_rel": rel,
                   "target_path": str(target_path), "target_rel": target_rel,
                   "label": label, "kind": kind, "binding": binding,
                   "extra": True, "sha256": str(raw.get("sha256") or ""),
                   "fixed_doc": ""}
        else:
            target_rel = _strip_control(rel)
            joined = Path(dest) / target_rel
            if deployment_bindings.escapes(joined.parent, dest):
                errors.append(f"清单路径不安全：{rel}（经符号链接越出目标根）")
                continue
            if joined.is_symlink() and deployment_bindings.escapes(joined, dest):
                errors.append(f"清单路径不安全：{rel}（目标处是越界的符号链接）")
                continue
            row = {"package_rel": rel, "manifest_rel": rel,
                   "target_path": str(joined), "target_rel": target_rel,
                   "label": target_rel, "kind": FIXED_DOC_KIND.get(rel, ""),
                   "binding": "", "extra": False,
                   "sha256": str(raw.get("sha256") or ""),
                   "fixed_doc": rel if rel in FIXED_DOC_KIND else ""}
        key = os.path.normcase(str(Path(row["target_path"]).resolve()))
        if key in seen:
            errors.append(f"清单重复目标：{row['label']}（{seen[key]}）")
            continue
        seen[key] = rel
        rows.append(row)
    return {"rows": rows, "errors": errors, "unresolved": unresolved}


def _strip_control(rel: str) -> str:
    return rel[len("control/"):] if rel.startswith("control/") else rel

__all__ = ["FIXED_DOC_KIND", "KINDS", "PACKAGE_DIR", "REWRITE_DOC_KINDS",
           "active_allowlist", "active_paths", "collect", "doc_row",
           "fixed_row", "package_rel", "read_doc", "resolve_rows",
           "split_remaps", "stage_members"]
