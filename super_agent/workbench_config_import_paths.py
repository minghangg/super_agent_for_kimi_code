"""Import-source resolution and export downloads for the browser surface."""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_config_transfer as transfer
from . import workbench_runtime_paths as runtime_paths

MAX_FILE_BYTES = transfer.MAX_FILE_BYTES


def list_disk_packages(root, *, configured=None, env=None) -> list[dict]:
    return runtime_paths.list_packages(root, configured=configured, env=env)


def _load_disk_json(root, label: str, env=None):
    path, problem = runtime_paths.disk_package(root, label, env=env)
    if path is None:
        return None, problem
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None, f"包超过单文件上限 {MAX_FILE_BYTES} 字节"
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"包读不出：{type(exc).__name__}"
    return raw, ""
def resolve_import_body(root, doc, operation: str, body: dict, *,
                        runtime_root=None, env=None) -> tuple[dict, str, str]:
    """Resolve ``upload_id``/``package_path`` references into the planner body.

    Returns ``(body, upload_id_used, error)``; errors never echo file bodies or
    arbitrary absolute paths.
    """
    body = dict(body or {})
    flags = {key: body.get(key) for key in (
        "include_sensitive", "allow_legacy_v2", "confirm_sensitive_overwrite",
        "confirm_credential_change", "remap", "deletions") if key in body}
    upload_id = str(body.get("upload_id") or "").strip()
    path_label = str(body.get("package_path") or "").strip()
    if operation == "config_import":
        raw = None
        if upload_id:
            meta, content, problem = transfer.load_upload(root, doc, upload_id,
                                                 runtime_root=runtime_root)
            if problem:
                return body, "", problem
            if meta.get("kind") != "config":
                return body, upload_id, "上传类型不是 config 导入包"
            raw = (content, "")
        elif path_label:
            raw = _load_disk_json(root, path_label, env=env)
        if raw is not None:
            content, problem = raw
            if problem:
                return body, upload_id, problem
            try:
                package = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                return body, upload_id, f"包不是合法 JSON：{type(exc).__name__}"
            if not isinstance(package, dict):
                return body, upload_id, "包顶层应是 JSON 对象"
            merged = {**package, **{k: v for k, v in flags.items() if v not in (None, "")}}
            kept = {key: body[key] for key in ("upload_id", "package_path") if body.get(key)}
            return {**merged, **kept}, upload_id, ""
        return body, "", ""
    if operation == "ledger_import":
        text = body.get("text")
        if upload_id:
            meta, content, problem = transfer.load_upload(root, doc, upload_id,
                                                 runtime_root=runtime_root)
            if problem:
                return body, "", problem
            if meta.get("kind") != "ledger":
                return body, upload_id, "上传类型不是 ledger 导入"
            text = content.decode("utf-8", "replace")
        elif path_label:
            raw, problem = _load_disk_json(root, path_label, env=env)
            if problem:
                return body, "", problem
            text = raw.decode("utf-8", "replace")
        if text is not None:
            body["text"] = text
        return body, upload_id, ""
    if operation == "rules_import":
        data = body.get("rules")
        if upload_id or path_label:
            if upload_id:
                meta, content, problem = load_upload(root, doc, upload_id,
                                                     runtime_root=runtime_root)
                if problem:
                    return body, "", problem
                if meta.get("kind") != "rules":
                    return body, upload_id, "上传类型不是 rules 导入"
            else:
                content, problem = _load_disk_json(root, path_label, env=env)
                if problem:
                    return body, "", problem
            try:
                parsed = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                return body, upload_id, f"rules 文件不是合法 JSON：{type(exc).__name__}"
            if not isinstance(parsed, dict):
                return body, upload_id, "rules 文件顶层应是 JSON 对象"
            data = parsed.get("rules") if isinstance(parsed.get("rules"), dict) else parsed
        if data is not None:
            body["rules"] = data
        return body, upload_id, ""
    return body, "", ""


def export_download(root, doc, operation: str, body: dict, *, engine=None):
    """Build an attachment (``name``, ``ctype``, ``text``) or a refusal result."""
    from . import workbench_config_service as service
    from .workbench_result import result

    body = dict(body or {})
    sensitive = body.get("include_sensitive") is True
    if sensitive and body.get("confirm") is not True:
        return result("config_export", ok=False, code="confirm_required",
                      errors=["敏感导出必须显式 confirm=true（POST＋CSRF＋confirm）"])
    if operation not in ("config_export", "ledger_export"):
        return result("config_export", ok=False, code="unknown_operation",
                      errors=[f"没有这个下载操作 {operation!r}"])
    out = service.export(root, doc, operation, body, engine=engine)
    if not out.get("ok"):
        return out
    text = out.get("text")
    if not isinstance(text, str):
        text = json.dumps(out.get("evidence") or {}, ensure_ascii=False)
    name = ("safkc-config-package-sensitive.json" if sensitive
            else "safkc-config-package.json") if operation == "config_export" \
        else "safkc-ledger-export.jsonl"
    ctype = ("application/json; charset=utf-8" if operation == "config_export"
             else "application/x-ndjson; charset=utf-8")
    return {"ok": True, "code": "ok", "name": name, "ctype": ctype,
            "text": text, "bytes": len(text.encode("utf-8")),
            "sensitive": sensitive, "operation": operation,
            "warnings": list(out.get("warnings") or [])}


__all__ = ["export_download", "list_disk_packages", "resolve_import_body"]
