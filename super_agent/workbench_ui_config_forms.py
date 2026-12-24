"""Real browser forms for every configuration capability (V4 §6.1).

Every section carries a ``<form method="post">`` and a submit button, with the
CSRF value in a hidden ``csrf`` field (no custom header needed) and actions built
from the current request origin. Fields, types and labels come from
:mod:`super_agent.workbench_config_capabilities`.
"""
from __future__ import annotations

import html

from . import workbench_config_capabilities as caps

RESTART_WORDS = {
    "immediate": "立即生效（引擎每轮读这张表）",
    "restart": "改后需重启引擎",
    "next_dispatch": "下次派单起生效",
}


def marker(restart: str) -> str:
    """The 「需重启／立即生效」 badge for one operation (裁定 B, 判据 9)."""
    text = RESTART_WORDS.get(restart, restart or "未标注（缺陷）")
    cls = "state--ok" if restart == "immediate" else "state--warn"
    return f'<span class="state {cls}">{html.escape(text)}</span>'


def field(ident: str, name: str, label: str, restart: str, options=(),
          *, required: bool = False, kind: str = "text") -> str:
    """One labelled control: select when options exist, else text/password/area."""
    input_id = f"{html.escape(ident)}-{html.escape(name)}"
    req = " required" if required else ""
    head = f'<label for="{input_id}">{html.escape(label)} {marker(restart)}</label>'
    if options:
        cells = "".join(f'<option value="{html.escape(str(option))}">'
                        f'{html.escape(str(option))}</option>' for option in options)
        return (f'{head}<select id="{input_id}" name="{html.escape(name)}"{req}>'
                f'<option value="">（不改）</option>{cells}</select>')
    if kind == "textarea":
        return (f'{head}<textarea id="{input_id}" name="{html.escape(name)}" '
                f'rows="3"{req}></textarea>')
    typ = "password" if kind == "password" else "text"
    return (f'{head}<input id="{input_id}" name="{html.escape(name)}" '
            f'type="{typ}" autocomplete="off"{req}>')


def _options(spec: dict, choosable: dict) -> tuple:
    if spec["name"] in choosable:
        return tuple(choosable[spec["name"]])
    if spec.get("choices"):
        return tuple(spec["choices"])
    if spec.get("type") == "bool":
        return ("true", "false")
    if spec.get("type") == "onoff":
        return ("on", "off")
    return ()


def _fields_html(operation: str, tag: str, specs: list[dict], restart: str,
                 choosable: dict) -> str:
    cells = []
    for spec in specs:
        ident = f"{operation}-{tag}"
        cells.append(field(
            ident, spec["name"], spec.get("label") or spec["name"], restart,
            _options(spec, choosable), required=bool(spec.get("required")),
            kind="textarea" if spec.get("type") == "textarea" else
            "password" if spec.get("type") == "password" else "text"))
    return '<div class="grid">' + "".join(cells) + "</div>"


def _hidden(name: str, value: str, *, ident: str = "") -> str:
    id_attr = f' id="{html.escape(ident)}"' if ident else ""
    return (f'<input type="hidden"{id_attr} name="{html.escape(name)}" '
            f'value="{html.escape(str(value))}">')


def _curl(origin: str, operation: str, csrf_header: str) -> str:
    base = f"{origin}/api/config/{operation}/preview.json"
    text = (f"curl -X POST '{base}?t=<token>' -H 'Content-Type: application/json' "
            f"-H '{csrf_header}: 1' -d '{{...}}'")
    return html.escape(text)


def _section_head(operation: str, tag: str, title: str) -> str:
    return (f'<section class="block" aria-labelledby="{html.escape(operation)}-'
            f'{html.escape(tag)}"><h3 id="{html.escape(operation)}-'
            f'{html.escape(tag)}">{html.escape(title)}'
            f'<span class="tag">{html.escape(tag)}</span></h3>')


def _operation_form(operation: str, meta: dict, data: dict) -> str:
    tag, title = meta["tag"], meta["title"]
    origin = str(data.get("origin") or "")
    csrf_value = str(data.get("csrf_value") or "")
    csrf_header = str(data.get("csrf") or "X-SAFKC-WRITE")
    restart = str((data.get("restart") or {}).get(operation) or "")
    choosable = (data.get("choosable") or {}).get(operation) or {}
    action = f"{origin}/config/write/{operation}/preview"
    specs = caps.fields(operation)
    body = [
        _section_head(operation, tag, title),
        f'<form method="post" action="{html.escape(action)}" class="token">',
        _hidden("csrf", csrf_value, ident=f"{operation}-{tag}-csrf"),
        _fields_html(operation, tag, specs, restart, choosable),
        '<div class="submit-row"><button type="submit">预览（preview）</button></div>',
        "</form>",
        f'<p class="hint">API 示例（当前 origin）：<code>{_curl(origin, operation, csrf_header)}</code></p>',
        '<p class="hint">预览后在同一页点确认：apply 表单带 <code>plan_token</code> + '
        '<code>"confirm": true</code>（API 仍为 <code>apply</code>）；'
        '字段或目标变化会要求重新预览。</p>',
        "</section>",
    ]
    return "".join(body)


def _import_form(operation: str, meta: dict, data: dict) -> str:
    tag, title = meta["tag"], meta["title"]
    origin = str(data.get("origin") or "")
    csrf_value = str(data.get("csrf_value") or "")
    csrf_header = str(data.get("csrf") or "X-SAFKC-WRITE")
    restart = str((data.get("restart") or {}).get(operation) or "")
    choosable = (data.get("choosable") or {}).get(operation) or {}
    kind = operation.split("_", 1)[0]
    action = f"{origin}/config/write/{operation}/preview"
    upload_action = f"{origin}/config/import/upload"
    specs = caps.fields(operation)
    extra_hint = ("只导两层：repo／project；全局层随包分发，不经导入写。"
                  if operation == "rules_import" else
                  "上传与 preview 分离：先上传暂存（或选择允许目录内的包），"
                  "预览只读并返回签名计划。")
    body = [
        _section_head(operation, tag, title),
        f'<form method="post" action="{html.escape(upload_action)}" '
        'enctype="multipart/form-data" class="token">',
        _hidden("csrf", csrf_value, ident=f"{operation}-{tag}-upload-csrf"),
        _hidden("kind", kind, ident=f"{operation}-{tag}-upload-kind"),
        f'<label for="{html.escape(operation)}-{html.escape(tag)}-file">上传文件'
        f'（{html.escape(kind)}） {marker(restart)}</label>',
        f'<input id="{html.escape(operation)}-{html.escape(tag)}-file" '
        'name="file" type="file" required>',
        '<div class="submit-row"><button type="submit">上传并暂存</button></div>',
        "</form>",
        f'<form method="post" action="{html.escape(action)}" class="token">',
        _hidden("csrf", csrf_value, ident=f"{operation}-{tag}-csrf"),
        _fields_html(operation, tag, specs, restart, choosable),
        '<div class="submit-row"><button type="submit">预览（preview）</button></div>',
        "</form>",
        f'<p class="hint">{html.escape(extra_hint)}</p>',
        '<p class="hint">预览后在确认页提交 apply（<code>apply</code>，'
        '<code>"confirm": true</code>）；字段、包哈希或目标变化会要求重新预览。</p>',
        f'<p class="hint">API 示例：<code>{_curl(origin, operation, csrf_header)}</code></p>',
        "</section>",
    ]
    return "".join(body)


def _export_form(operation: str, meta: dict, data: dict) -> str:
    tag, title = meta["tag"], meta["title"]
    origin = str(data.get("origin") or "")
    csrf_value = str(data.get("csrf_value") or "")
    action = f"{origin}/config/export/{operation}"
    specs = caps.fields(operation)
    cells = []
    for spec in specs:
        if spec.get("type") == "bool":
            cells.append(
                f'<label for="{html.escape(operation)}-{html.escape(tag)}-'
                f'{html.escape(spec["name"])}">{html.escape(spec["label"])} '
                f'{marker("immediate")}</label>'
                f'<input id="{html.escape(operation)}-{html.escape(tag)}-'
                f'{html.escape(spec["name"])}" name="{html.escape(spec["name"])}" '
                'type="checkbox" value="true">')
        else:
            cells.append(
                f'<label for="{html.escape(operation)}-{html.escape(tag)}-'
                f'{html.escape(spec["name"])}">{html.escape(spec["label"])} '
                f'{marker("immediate")}</label>'
                f'<input id="{html.escape(operation)}-{html.escape(tag)}-'
                f'{html.escape(spec["name"])}" name="{html.escape(spec["name"])}" '
                'type="text" autocomplete="off">')
    body = [
        _section_head(operation, tag, title),
        f'<form method="post" action="{html.escape(action)}" class="token">',
        _hidden("csrf", csrf_value, ident=f"{operation}-{tag}-csrf"),
        '<div class="grid">' + "".join(cells) + "</div>",
        '<div class="submit-row"><button type="submit">下载文件（POST＋CSRF）</button></div>',
        "</form>",
        '<p class="hint">导出返回真实文件下载（固定安全文件名）。敏感下载必须 '
        'POST＋CSRF＋confirm；普通导出也可 GET。</p>',
        "</section>",
    ]
    return "".join(body)


def render(data: dict) -> str:
    """Every form section: write operations, imports, then exports."""
    data = data or {}
    body = ["<h2>写操作（能力注册表驱动）</h2>",
            '<p class="hint">每个操作都有真实表单：提交 preview 查看 diff，'
            '再在预览页确认 apply。无 JavaScript 也能完成；API 仍保留 '
            '/api/config/... 与 X-SAFKC-WRITE。</p>']
    for operation, meta in caps.operations("form").items():
        body.append(_operation_form(operation, meta, data))
    for operation, meta in caps.operations("import").items():
        body.append(_import_form(operation, meta, data))
    for operation, meta in caps.operations("export").items():
        body.append(_export_form(operation, meta, data))
    return "".join(body)


__all__ = ["RESTART_WORDS", "field", "marker", "render"]
