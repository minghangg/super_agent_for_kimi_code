"""Browser routes: /config/write, upload, download and credentials pages (V4 §6.1)."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import workbench_config_capabilities as caps
from . import workbench_config_import_paths as import_paths
from . import workbench_config_transfer as transfer
from . import workbench_config_service as service
from . import workbench_ui_config as config_mod
from . import workbench_ui_config_web as web_mod
from . import workbench_ui_csrf as csrf_mod
from . import workbench_ui_form_parse as form_parse
from . import workbench_ui_write as write_mod
from .launcher_parts.readapi import host_allowed

WRITE_PREFIX = "/config/write/"
UPLOAD_PATH = "/config/import/upload"
EXPORT_PREFIX = "/config/export/"
_CREDENTIAL_HIDDEN = ("project_credential_set", "project_credential_clear")


def origin_of(handler) -> str:
    host = str(handler.headers.get("Host") or "").strip()
    if host_allowed(host):
        return f"http://{host}"
    host, port = handler.server.server_address[:2]
    return f"http://{host}:{port}"


def route(path: str):
    """``(operation, suffix)`` for ``/config/write/<op>/preview|apply``."""
    if not path.startswith(WRITE_PREFIX):
        return None
    parts = [part for part in path[len(WRITE_PREFIX):].split("/") if part]
    if len(parts) != 2 or parts[1] not in ("preview", "apply"):
        return None
    operation = parts[0]
    meta = caps.spec(operation)
    if meta is None or meta.get("kind") not in ("form", "import", "credential"):
        return None
    if operation not in service.PLANNERS:
        return None
    return operation, parts[1]


def upload_route(path: str) -> bool:
    return path == UPLOAD_PATH


def export_route(path: str):
    if not path.startswith(EXPORT_PREFIX):
        return None
    operation = path[len(EXPORT_PREFIX):].strip("/")
    return operation if operation in ("config_export", "ledger_export") else None


def _wants_json(handler) -> bool:
    accept = str(handler.headers.get("Accept") or "")
    query = urlsplit(handler.path).query
    return "application/json" in accept or parse_qs(query).get("format") == ["json"]


def _root_doc(insp: dict) -> tuple[Path, dict, dict, Path]:
    ev = (insp or {}).get("evidence") or {}
    root = Path(str(ev.get("root") or ""))
    cfg = Path(str(ev.get("config_path") or (root / "config" / "agent.json")))
    doc, problem = config_mod.document(cfg)
    engine_ctx = ev.get("engine_config") or {}
    return root, doc, engine_ctx, cfg


def read_form_body(handler, max_body: int):
    ctype = str(handler.headers.get("Content-Type") or "").lower()
    if "application/x-www-form-urlencoded" not in ctype:
        transfer._refuse(handler, 415, "content_type",
                         "表单请求必须使用 application/x-www-form-urlencoded")
    raw_len = str(handler.headers.get("Content-Length") or "").strip()
    try:
        length = int(raw_len)
    except ValueError:
        transfer._refuse(handler, 411, "length_required", "表单请求必须带 Content-Length")
    if length < 0 or length > max_body:
        transfer._refuse(handler, 413, "body_too_large",
                         f"表单体上限 {max_body} 字节，实际声明 {length}")
    raw = handler.rfile.read(length) if length else b""
    if len(raw) != length:
        raise transfer.UploadError(400, "body_truncated",
                                   f"表单声明 {length} 字节，实到 {len(raw)} 字节")
    return form_parse.parse_query(raw)


def _csrf_ok(handler, form: dict, header: str = write_mod.CSRF_HEADER) -> bool:
    given = form_parse.first(form, csrf_mod.FIELD)
    if csrf_mod.matches(handler.server.gate, handler, given):
        return True
    return bool(str(handler.headers.get(header) or "").strip())


def _bool_field(form: dict, name: str) -> bool:
    return form_parse.first(form, name).strip().lower() in ("1", "true", "on", "yes")


def _status(out: dict) -> int:
    if out.get("ok"):
        return 200
    if out.get("code") in ("sources_disagree", "maintenance_busy", "plan_stale"):
        return 409
    return 400


def render_get(handler, name: str, insp: dict) -> str:
    from . import workbench_ui_config_credentials_page as cred_page
    from . import workbench_ui_config_page as page_mod

    gate = handler.server.gate
    csrf = csrf_mod.value(gate, handler)
    origin = origin_of(handler)
    if name == "config-credentials":
        return cred_page.render(cred_page.view(insp, csrf=csrf, origin=origin))
    data = page_mod.view(insp, csrf=csrf, origin=origin)
    return page_mod.render(data)


def _send_page(handler, status: int, body: str) -> None:
    handler._html(status, body, extra=handler._cookie_header())


def handle_get(handler, path: str, query: str) -> bool:
    """Answer the two special GET routes; ``False`` lets the registry render."""
    if path.startswith(EXPORT_PREFIX):
        export_get(handler, path, query)
        return True
    from . import workbench_ui_registry as registry

    row = registry.find("path", path)
    if row is not None and row.name in ("config-write", "config-credentials"):
        _send_page(handler, 200, render_get(handler, row.name,
                                            handler.server.inspection()))
        return True
    if row is not None and row.name == "migration":
        from . import workbench_ui_migration_page as migration_page

        gate = handler.server.gate
        data = migration_page.view(
            handler.server.inspection(), query or "",
            csrf=csrf_mod.value(gate, handler), origin=origin_of(handler),
            runtime_root=getattr(handler.server, "runtime_root", None))
        _send_page(handler, 200, migration_page.render(data))
        return True
    return False


def _send_json(handler, status: int, payload) -> None:
    handler._json(status, payload, extra=handler._cookie_header())


def _write_error_page(handler, title: str, code: str, errors, status: int = 400):
    from . import workbench_ui_config_result as result_page

    _send_page(handler, status, result_page.render_error(title, code, list(errors or [])))


def _after_parse(handler, operation: str, form: dict):
    """CSRF, typed body and import-source resolution; returns ``(body, err)``."""
    if not _csrf_ok(handler, form):
        return None, (403, "csrf", ["表单校验失败：请重新打开页面（csrf 字段缺失或不匹配）"])
    body, errors = form_parse.typed_body(operation, form)
    if errors:
        return None, (400, "form_invalid", errors)
    root, doc, engine_ctx, _cfg = _root_doc(handler.server.inspection())
    runtime_root = getattr(handler.server, "runtime_root", None)
    body, upload_id, problem = import_paths.resolve_import_body(
        root, doc, operation, body, runtime_root=runtime_root)
    if problem:
        if upload_id:
            transfer.cleanup_upload(root, doc, upload_id, runtime_root=runtime_root)
        return None, (400, "import_source_invalid", [problem])
    if operation in ("config_import", "ledger_import", "rules_import") and \
            not web_mod.embed_safe(operation, body):
        if upload_id:
            transfer.cleanup_upload(root, doc, upload_id, runtime_root=runtime_root)
        return None, (400, "upload_required", [
            "敏感或大包请先上传到受控暂存（上传与 preview 分离），不要把正文塞进表单"])
    return (body, upload_id, root, doc, engine_ctx), None


def handle_write_post(handler, found) -> None:
    operation, suffix = found
    title = caps.OPERATIONS.get(operation, {}).get("title", operation)
    try:
        form = read_form_body(handler, write_mod.limit_for(operation))
    except transfer.UploadError as exc:
        if _wants_json(handler):
            _send_json(handler, exc.status, {"ok": False, "code": exc.code,
                                             "detail": exc.detail})
        else:
            _write_error_page(handler, title, exc.code, [exc.detail], exc.status)
        return
    resolved, err = _after_parse(handler, operation, form)
    if err is not None:
        status, code, errors = err
        _write_error_page(handler, title, code, errors, status)
        return
    body, upload_id, root, doc, engine_ctx = resolved
    runtime_root = getattr(handler.server, "runtime_root", None)
    if suffix == "apply" and not _bool_field(form, "confirm"):
        if upload_id:
            transfer.cleanup_upload(root, doc, upload_id, runtime_root=runtime_root)
        _write_error_page(handler, title, "confirm_required",
                          ["apply 必须带 confirm=true"], 400)
        return
    gate = handler.server.gate
    from . import workbench_ui_config_result as result_page

    status, page_html = 400, ""
    try:
        if suffix == "preview":
            out = web_mod.preview_plan(root, doc, operation, body, gate=gate,
                                       engine=engine_ctx,
                                       runtime_root=runtime_root)
            if not out.get("ok"):
                status = _status(out)
                page_html = result_page.render_error(
                    title, out.get("code") or "refused",
                    out.get("errors") or ["预览未通过"])
            else:
                status = 200
                page_html = result_page.render_preview(
                    out, operation=operation, body=body,
                    csrf=csrf_mod.value(gate, handler),
                    origin=origin_of(handler),
                    embed=web_mod.embed_safe(operation, body))
        else:
            out = web_mod.apply_plan(root, doc, operation, body,
                                     form_parse.first(form, "plan_token"),
                                     gate=gate, engine=engine_ctx,
                                     runtime_root=runtime_root)
            status = _status(out)
            page_html = result_page.render_result(out, operation=operation)
    except transfer.UploadError as exc:
        status = exc.status
        page_html = result_page.render_error(title, exc.code, [exc.detail])
    finally:
        keep = suffix == "preview" and status == 200
        if upload_id and not keep:
            transfer.cleanup_upload(root, doc, upload_id, runtime_root=runtime_root)
    _send_page(handler, status, page_html)


def handle_upload(handler) -> None:
    try:
        fields, files = transfer.read_multipart(handler)
    except transfer.UploadError as exc:
        if _wants_json(handler):
            _send_json(handler, exc.status, {"ok": False, "code": exc.code,
                                             "detail": exc.detail})
        else:
            _write_error_page(handler, "上传配置包", exc.code, [exc.detail], exc.status)
        return
    title = "上传配置包"
    if not _csrf_ok(handler, fields):
        _write_error_page(handler, title, "csrf",
                          ["上传表单校验失败：csrf 字段缺失或不匹配"], 403)
        return
    root, doc, _engine_ctx, _cfg = _root_doc(handler.server.inspection())
    runtime_root = getattr(handler.server, "runtime_root", None)
    kind = form_parse.first(fields, "kind").strip().lower()
    chosen = next((item for item in files if item.get("name") == "file"),
                  files[0] if files else None)
    if chosen is None:
        _write_error_page(handler, title, "file_required",
                          ["上传表单必须带 file 字段"], 400)
        return
    meta, problem = transfer.stage_upload(
        root, doc, kind, chosen.get("filename") or "upload",
        chosen.get("bytes") or b"", runtime_root=runtime_root)
    if problem:
        _write_error_page(handler, title, "upload_refused", [problem], 400)
        return
    operation = {"config": "config_import", "ledger": "ledger_import",
                 "rules": "rules_import"}.get(kind, "")
    if _wants_json(handler):
        _send_json(handler, 200, {"ok": True, **meta})
        return
    from . import workbench_ui_config_result as result_page

    gate = handler.server.gate
    body = result_page.render_upload(
        meta, operation=operation, csrf=csrf_mod.value(gate, handler),
        origin=origin_of(handler))
    _send_page(handler, 200, body)


def _send_export(handler, out: dict) -> None:
    extra = {"Content-Disposition": f'attachment; filename="{out["name"]}"',
             "X-SAFKC-Export-Sensitive": "1" if out.get("sensitive") else "0"}
    handler._send(200, out["text"], ctype=out["ctype"], extra=extra)


def export_post(handler) -> None:
    try:
        form = read_form_body(handler, write_mod.limit_for("config_import"))
    except transfer.UploadError as exc:
        _send_json(handler, exc.status, {"ok": False, "code": exc.code,
                                         "detail": exc.detail})
        return
    if not _csrf_ok(handler, form):
        _send_json(handler, 403, {"ok": False, "code": "csrf",
                                  "detail": "下载表单 csrf 缺失或不匹配"})
        return
    operation = export_route(urlsplit(handler.path).path)
    root, doc, engine_ctx, _cfg = _root_doc(handler.server.inspection())
    body = {}
    for name in ("repo", "since", "until"):
        value = form_parse.first(form, name).strip()
        if value:
            body[name] = value
    if _bool_field(form, "include_sensitive"):
        body["include_sensitive"] = True
    if _bool_field(form, "confirm"):
        body["confirm"] = True
    out = import_paths.export_download(root, doc, operation, body, engine=engine_ctx)
    if not out.get("ok"):
        _send_json(handler, _status(out), out)
        return
    _send_export(handler, out)


def export_get(handler, path: str, query: str) -> None:
    operation = export_route(path)
    fields = parse_qs(query or "", keep_blank_values=True)
    if any(str(value).strip().lower() in ("1", "true", "on", "yes")
           for value in fields.get("include_sensitive") or []):
        _send_json(handler, 405, {"ok": False, "code": "post_required",
                                  "detail": "敏感下载必须 POST＋CSRF＋confirm，不接受 GET"})
        return
    root, doc, engine_ctx, _cfg = _root_doc(handler.server.inspection())
    body = {name: (fields.get(name) or [""])[0] for name in ("repo", "since", "until")
            if (fields.get(name) or [""])[0]}
    out = import_paths.export_download(root, doc, operation, body, engine=engine_ctx)
    if not out.get("ok"):
        _send_json(handler, _status(out), out)
        return
    _send_export(handler, out)


__all__ = ["UPLOAD_PATH", "WRITE_PREFIX", "export_get", "export_post",
           "export_route", "handle_get", "handle_upload", "handle_write_post",
           "origin_of", "read_form_body", "render_get", "route", "upload_route"]
