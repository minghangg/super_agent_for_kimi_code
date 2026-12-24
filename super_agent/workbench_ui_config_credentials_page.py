"""Protected project-credential page: masks and set/clear forms (V4 §6.5)."""
from __future__ import annotations

import html

from . import workbench_config_capabilities as caps
from . import workbench_ui_config_forms as forms
from . import workbench_ui_credentials as credential_view
from .workbench_ui_page import page, warnings


def view(insp: dict, *, csrf: str = "", origin: str = "") -> dict:
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp.get("errors") or []),
                "warnings": list(insp.get("warnings") or [])}
    from pathlib import Path

    root = Path(insp["evidence"]["root"])
    section = credential_view.section(root)
    rows = list(section.get("rows") or [])
    return {"ok": True, "warnings": list(insp.get("warnings") or []),
            "root": str(root), "section": section, "projects": rows,
            "csrf_value": csrf, "origin": origin}


def _form(operation: str, meta: dict, data: dict) -> str:
    tag, title = meta["tag"], meta["title"]
    origin = str(data.get("origin") or "")
    action = f"{origin}/config/write/{operation}/preview"
    cells = []
    for spec in caps.fields(operation):
        ident = f"{operation}-{tag}-{spec['name']}"
        cells.append(
            f'<label for="{html.escape(ident)}">{html.escape(spec["label"])} '
            f'{forms.marker("immediate")}</label>'
            f'<input id="{html.escape(ident)}" name="{html.escape(spec["name"])}" '
            f'type="{"password" if spec.get("type") == "password" else "text"}" '
            f'name="{html.escape(spec["name"])}" autocomplete="off" required>')
    return (f'<section class="block" aria-labelledby="{html.escape(operation)}-'
            f'{html.escape(tag)}"><h3 id="{html.escape(operation)}-{html.escape(tag)}">'
            f'{html.escape(title)}<span class="tag">{html.escape(tag)}</span></h3>'
            f'<form method="post" action="{html.escape(action)}" class="token">'
            f'<input type="hidden" name="csrf" '
            f'value="{html.escape(str(data.get("csrf_value") or ""))}">'
            '<div class="grid">' + "".join(cells) + "</div>"
            '<div class="submit-row"><button type="submit">预览（只给项目/目标/掩码）'
            "</button></div></form>"
            '<p class="hint">值只写不读回；预览与结果都只显示尾 4 位掩码。'
            "确认时需再次输入同一 token 以重新绑定签名计划。</p></section>")


def render(data: dict) -> str:
    title = "项目凭据"
    if not data.get("ok"):
        return page(title, warnings(list(data.get("errors") or ["没有可显示的配置"]),
                                    level="未能读取"), here="config-credentials")
    body = [warnings(data.get("warnings") or []),
            '<p class="hint">独立受保护区域：全配置 diff 页不放置凭据输入框；'
            "预览只返回项目、目标与掩码；密码设置仍走独立登录／设置流程。</p>"]
    body.append(credential_view.render(data.get("section") or {},
                                       table=__import__(
                                           "super_agent.workbench_ui_page",
                                           fromlist=["table"]).table,
                                       warnings=warnings))
    for operation, meta in caps.operations("credential").items():
        body.append(_form(operation, meta, data))
    body.append('<p class="hint"><a href="/config/write">← 配置写操作</a></p>')
    return page(title, "".join(body), here="config-credentials")


__all__ = ["render", "view"]
