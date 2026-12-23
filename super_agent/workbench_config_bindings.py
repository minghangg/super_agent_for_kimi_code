"""Path bindings, explicit remaps and document path rewriting (V4 §5.4).

Member files are named by symbolic bindings (``root://``, ``project://<key>/…``,
``session://root``, ``external:<kind>``) instead of an old machine's absolute
path. An ``external:<kind>`` member needs an explicit remap target; a binding
the target cannot answer is refused rather than guessed. The same pass rewrites
path declarations in agent/engine/allowlist documents so the declaration and
the file landing place come from one planned value.
"""
from __future__ import annotations

import os
from pathlib import Path

#: ``kind -> canonical external binding label``.
FORBIDDEN_ROOT_DIRS = frozenset({"data", "state", "sessions", "backups", "trash"})

EXTERNAL_KINDS = {
    "engine": "external:engine",
    "allowlist": "external:allowlist",
    "allowlist_overlay": "external:overlay",
    "overlay": "external:overlay",
    "gh_projects": "external:gh_projects",
    "model_profiles": "external:model_profiles",
    "models": "external:model_profiles",
    "roles": "external:roles",
    "rules": "external:rules",
    "auth": "external:auth",
}

#: Remap keys accepted on the command line / API for member kinds.
REMAP_ALIASES = {
    "overlay": "allowlist_overlay",
    "allowlist_overlay": "allowlist_overlay",
    "model": "model_profiles",
    "models": "model_profiles",
    "model_profiles": "model_profiles",
    "gh_projects": "gh_projects",
    "engine": "engine",
    "allowlist": "allowlist",
    "roles": "roles",
    "workbench_ui": "workbench_ui",
    "rules": "rules",
    "auth": "auth",
}

#: Path declarations rewritten inside each document kind.
def kind_name(kind) -> str:
    key = str(kind or "").strip().lower()
    return REMAP_ALIASES.get(key, key)


def binding_for_path(root, path, kind: str) -> str:
    """The symbolic binding for ``path`` under ``root`` (never a basename)."""
    target = Path(path).resolve()
    base = Path(root).resolve()
    try:
        rel = target.relative_to(base).as_posix()
        return "root://" + rel
    except ValueError:
        return EXTERNAL_KINDS.get(kind_name(kind), f"external:{kind_name(kind)}")


def parse_binding(value) -> tuple[dict | None, str]:
    text = str(value or "").strip()
    if text.startswith("root://"):
        rel = text[len("root://"):]
        if rel.startswith("/") or Path(rel).is_absolute() or ".." in rel.split("/"):
            return None, f"绑定路径非法：{value!r}"
        return {"scheme": "root", "rel": rel}, ""
    if text.startswith("project://"):
        rest = text[len("project://"):]
        key, sep, field = rest.partition("/")
        if not key or not sep or field not in ("cwd", "rules", "rules_root", "runtime"):
            return None, f"project:// 需要 <key>/cwd|rules|runtime，实际 {value!r}"
        if "/" in key or "\\" in key or key in (".", ".."):
            return None, f"项目键不能是路径：{key!r}"
        return {"scheme": "project", "key": key, "field": field}, ""
    if text == "session://root":
        return {"scheme": "session", "target": "root"}, ""
    if text.startswith("external:"):
        kind = text[len("external:"):].strip()
        if not kind:
            return None, "external: 后缺少 kind"
        return {"scheme": "external", "kind": kind, "binding": text}, ""
    return None, f"不支持的绑定 {value!r}（只支持 root://、project://、session://root、external:<kind>）"


def payload_key(binding: str) -> str:
    """The key a member's payload lives under in the package."""
    parsed, problem = parse_binding(binding)
    if problem or not parsed:
        return str(binding)
    if parsed["scheme"] == "root":
        return parsed["rel"]
    return str(binding)


def parse_remap(raw) -> tuple[dict, str]:
    """``(remap_dict, problem)`` from dict / ``["K=V"]`` / pairs."""
    if raw in (None, "", [], ()):
        return {}, ""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}, ""
    out: dict = {}
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    for item in items:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            key, value = str(item[0]), str(item[1])
        else:
            text = str(item)
            if "=" not in text:
                return {}, f"--remap 需要 KIND=PATH 或 OLD=NEW 形式，实际 {text!r}"
            key, value = text.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not value:
            return {}, f"--remap 两端不能为空：{item!r}"
        out[key] = value
    return out, ""


def remap_for(remap: dict, kind: str, binding: str = "") -> str:
    """The explicit target for one member kind/binding, or ``""``."""
    keys = []
    if binding:
        keys.extend([binding, binding[len("external:"):] if
                     binding.startswith("external:") else binding])
    canonical = kind_name(kind)
    keys.extend([canonical, str(kind or ""), *[
        alias for alias, target in REMAP_ALIASES.items() if target == canonical]])
    for key in keys:
        if key and key in remap:
            value = str(remap[key]).strip()
            if value and value not in ("",):
                return value
    return ""


def _anchor_value(raw, root) -> Path:
    path = Path(os.path.expanduser(str(raw)))
    return path if path.is_absolute() else Path(root) / path


def _session_root(doc: dict | None, root) -> Path | None:
    doc = doc if isinstance(doc, dict) else {}
    paths = doc.get("paths") if isinstance(doc.get("paths"), dict) else {}
    agent = doc.get("agent") if isinstance(doc.get("agent"), dict) else {}
    for raw in (paths.get("sessions_dir"), agent.get("session_root"),
                doc.get("session_root")):
        text = str(raw or "").strip()
        if text and "://" not in text:
            return _anchor_value(text, root).resolve()
    return None


def _project_path(binding: dict, allowlist: dict | None, root) -> tuple[Path | None, str]:
    key, field = binding["key"], binding["field"]
    projects = ((allowlist or {}).get("projects") or {}) \
        if isinstance(allowlist, dict) else {}
    entry = projects.get(key)
    if not isinstance(entry, dict):
        return None, f"project://{key} 在目标 allowlist 中不存在"
    if field == "cwd":
        raw = str(entry.get("cwd") or "").strip()
        if not raw:
            return None, f"项目 {key} 没有 cwd"
        return _anchor_value(raw, root).resolve(), ""
    if field in ("rules", "rules_root"):
        raw = entry.get("rules_root")
        if isinstance(raw, dict):
            raw = raw.get("path")
            anchor = "workbench" if isinstance(entry.get("rules_root"), dict) and \
                entry.get("rules_root", {}).get("anchor") == "workbench" else "cwd"
            if raw and anchor == "cwd":
                cwd = str(entry.get("cwd") or ".").strip()
                return (_anchor_value(cwd, root) / str(raw)).resolve(), ""
        if raw:
            return _anchor_value(raw, root).resolve(), ""
        cwd = str(entry.get("cwd") or ".").strip() or "."
        return (_anchor_value(cwd, root) / ".kimi" / "rules").resolve(), ""
    return None, f"project://{key}/{field} 在配置包中没有落点规则"


def forbidden_target(root, path) -> str:
    """Why writing ``path`` is forbidden (runtime dirs / dir target), or ``""``."""
    target = Path(path)
    base = Path(root).resolve()
    try:
        rel = target.resolve().relative_to(base)
    except (ValueError, OSError):
        return ""
    if rel.parts and rel.parts[0] in FORBIDDEN_ROOT_DIRS:
        return f"目标落在运行态目录 {rel.parts[0]}/：配置包不写运行态"
    if target.exists() and target.is_dir():
        return "目标路径是目录"
    return ""


def resolve_binding(binding, *, root, doc=None, allowlist=None, remap=None,
                    kind="") -> tuple[Path | None, str]:
    """Resolve one binding to an absolute target path; ``(None, reason)`` when not."""
    parsed, problem = parse_binding(binding)
    if problem or not parsed:
        return None, problem or f"无法解析绑定 {binding!r}"
    base = Path(root).resolve()
    scheme = parsed["scheme"]
    if scheme == "root":
        target = (base / parsed["rel"]).resolve() if parsed["rel"] else base
        try:
            target.relative_to(base)
        except ValueError:
            return None, f"{binding} 经符号链接逃出工作台根"
        return target, forbidden_target(base, target)
    if scheme == "project":
        path, reason = _project_path(parsed, allowlist, base)
        if path is None:
            return None, reason
        return path, forbidden_target(base, path)
    if scheme == "session":
        path = _session_root(doc, base)
        if path is None:
            opened = str((remap or {}).get("session_root") or "").strip()
            if opened:
                path = Path(opened).expanduser().resolve()
            else:
                return None, "session://root 需要目标声明 session_root 或 --remap session_root=<dir>"
        return path, forbidden_target(base, path)
    target_raw = remap_for(remap or {}, parsed["kind"], binding)
    if not target_raw:
        return None, (f"未解析的外部绑定 {binding}：请用 --remap "
                      f"{kind_name(parsed['kind'] or kind)}=<目标路径>")
    target = _anchor_value(target_raw, base).resolve()
    return target, forbidden_target(base, target)


__all__ = ["EXTERNAL_KINDS", "FORBIDDEN_ROOT_DIRS", "REMAP_ALIASES",
           "binding_for_path", "forbidden_target", "kind_name", "parse_binding",
           "parse_remap", "payload_key", "remap_for", "resolve_binding"]
