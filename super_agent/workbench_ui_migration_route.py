"""POST routes for migration job preview/confirm (browser forms, hidden CSRF)."""
from __future__ import annotations

from . import migration_jobs as jobs
from . import workbench_ui_config_route as config_route
from . import workbench_ui_csrf as csrf_mod
from . import workbench_ui_form_parse as form_parse
from . import workbench_ui_migration_page as page_mod
from . import workbench_ui_write as write_mod

PREVIEW_PATH = "/migration/preview"
CONFIRM_PATH = "/migration/confirm"


def route(path: str):
    if path == PREVIEW_PATH:
        return "preview"
    if path == CONFIRM_PATH:
        return "confirm"
    return None


def _send(handler, status: int, body: str) -> None:
    handler._html(status, body, extra=handler._cookie_header())


def _remaps(form: dict) -> dict:
    out: dict = {}
    for line in form_parse.first(form, "remaps").splitlines():
        text = line.strip()
        if not text:
            continue
        key, sep, value = text.partition("=")
        if sep and key.strip() and value.strip():
            out[key.strip()] = value.strip()
    for raw in form_parse.all_values(form, "remap"):
        key, sep, value = str(raw).partition("=")
        if sep and key.strip() and value.strip():
            out[key.strip()] = value.strip()
    return out


def _int_field(form: dict, name: str):
    raw = form_parse.first(form, name).strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return raw


def _error(handler, title: str, out: dict) -> None:
    _send(handler, config_route._status(out), page_mod.render_error(
        title, str(out.get("code") or "refused"),
        list(out.get("errors") or ["请求未通过"])))


def handle_post(handler, action: str) -> None:
    title = "迁移预览" if action == "preview" else "确认迁移任务"
    try:
        form = config_route.read_form_body(handler, 256 * 1024)
    except Exception as exc:  # noqa: BLE001  UploadError carries status/code
        status = int(getattr(exc, "status", 400))
        _send(handler, status, page_mod.render_error(
            title, str(getattr(exc, "code", "bad_request")),
            [str(getattr(exc, "detail", exc))]))
        return
    if not config_route._csrf_ok(handler, form):
        _send(handler, 403, page_mod.render_error(
            title, "csrf", ["表单校验失败：请重新打开页面（csrf 字段缺失或不匹配）"]))
        return
    root, _doc, _engine_ctx, _cfg = config_route._root_doc(
        handler.server.inspection())
    runtime_root = getattr(handler.server, "runtime_root", None)
    if action == "preview":
        kind = form_parse.first(form, "kind").strip().lower() or "export"
        out = jobs.preview_job(
            root, kind=kind, source=(str(root) if kind in ("export", "clone") else None),
            target=form_parse.first(form, "target").strip() or None,
            package=form_parse.first(form, "package").strip() or None,
            remaps=_remaps(form), session_root=form_parse.first(form, "session_root").strip(),
            include_sensitive=config_route._bool_field(form, "include_sensitive"),
            history_days=_int_field(form, "history_days"),
            artifact_days=_int_field(form, "artifact_days"),
            runtime_root=runtime_root, require_allowed_package=True)
        if not out.get("ok"):
            _error(handler, title, out)
            return
        gate = handler.server.gate
        _send(handler, 200, page_mod.render_preview(
            out, csrf=csrf_mod.value(gate, handler),
            origin=config_route.origin_of(handler)))
        return
    out = jobs.confirm_job(
        root, form_parse.first(form, "job_id").strip(),
        form_parse.first(form, "plan_token").strip(),
        runtime_root=runtime_root, launch=True)
    if not out.get("ok"):
        _error(handler, title, out)
        return
    _send(handler, 200, page_mod.render_confirm(out))


__all__ = ["CONFIRM_PATH", "PREVIEW_PATH", "handle_post", "route"]
