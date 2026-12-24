"""HTML result pages for browser preview/apply/upload/download flows."""
from __future__ import annotations

import html
import json

from . import workbench_config_capabilities as caps
from . import workbench_config_diff as diff_mod
from .workbench_ui_page import page, table, warnings

_SECRET_NAMES = ("token", "password")


def _safe_rows(evidence: dict) -> list[list[str]]:
    rows = []
    for key in ("rows", "diff", "effective_diff", "deletions"):
        value = evidence.get(key)
        if isinstance(value, list):
            for row in value:
                if isinstance(row, dict):
                    rows.append(row)
    for member in evidence.get("members") or []:
        if isinstance(member, dict):
            rows.extend(row for row in member.get("rows") or []
                        if isinstance(row, dict))
    return rows


def _diff_table(evidence: dict) -> str:
    rows = _safe_rows(evidence)
    cells = []
    for row in rows:
        path = str(row.get("path") or "")
        kind = str(row.get("kind") or "")
        before = diff_mod.render_value(row.get("before"))
        after = diff_mod.render_value(row.get("after"))
        cells.append([html.escape(path), html.escape(kind),
                      html.escape(before), html.escape(after)])
    return table(["路径", "变化", "之前", "之后"], cells,
                 caption="逐文件 / 逐字段 diff", empty="没有差异行")


def _hidden(name: str, value) -> str:
    text = value if isinstance(value, str) else (
        json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list))
        else ("true" if value is True else "false" if value is False else str(value)))
    return (f'<input type="hidden" name="{html.escape(name)}" '
            f'value="{html.escape(text)}">')


def _form_value(value) -> str:
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "" if value is None else str(value)


def _apply_fields(operation: str, body: dict, embed: bool) -> str:
    specs = {spec["name"]: spec for spec in caps.fields(operation)}
    if operation == "config_import" and embed and not (
            body.get("upload_id") or body.get("package_path")):
        package = {k: v for k, v in (body or {}).items()
                   if k not in ("confirm", "plan_token", "csrf")}
        return ('<div class="grid">'
                + _hidden("package", json.dumps(package, ensure_ascii=False))
                + "</div>")
    refs = bool(body.get("upload_id") or body.get("package_path"))
    keep_refs = {"upload_id", "package_path", "include_sensitive",
                 "allow_legacy_v2", "confirm_sensitive_overwrite",
                 "confirm_credential_change", "remap", "deletions", "repo"}
    parts = []
    for key, value in (body or {}).items():
        if str(key).startswith("_") or key in ("confirm", "plan_token", "csrf"):
            continue
        if operation in ("config_import", "ledger_import", "rules_import") and                 refs and key not in keep_refs:
            continue
        spec = specs.get(key) or {}
        if key in _SECRET_NAMES or spec.get("type") == "password":
            continue
        if not embed:
            continue
        parts.append(_hidden(key, _form_value(value)))
    return '<div class="grid">' + "".join(parts) + "</div>"


def render_preview(out: dict, *, operation: str, body: dict, csrf: str,
                   origin: str, embed: bool = True) -> str:
    """Preview page: diff, warnings, plan hash and the confirm/apply form."""
    title = caps.OPERATIONS.get(operation, {}).get("title", operation)
    if not out.get("ok"):
        lines = list(out.get("errors") or ["预览未通过"])
        body_html = (warnings(lines, level=out.get("code") or "未通过")
                     + '<p class="hint"><a href="/config/write">← 回到配置写操作</a></p>')
        return page(f"预览未通过 · {title}", body_html, here="config-write")
    evidence = out.get("evidence") or {}
    summary = [["目标", html.escape(str(evidence.get("target") or ""))],
               ["重启级别", html.escape(str(evidence.get("restart") or ""))],
               ["plan_hash", html.escape(str(out.get("plan_hash") or ""))]]
    for key, label in (("project", "项目"), ("mask", "掩码"),
                       ("revision_before", "revision_before"),
                       ("revision_after", "revision_after"),
                       ("package_hash", "package_hash"),
                       ("package_version", "包版本")):
        value = evidence.get(key)
        if value not in (None, ""):
            summary.append([label, html.escape(str(value))])
    parts = [warnings(list(out.get("warnings") or [])),
             '<section class="block" aria-labelledby="preview-summary">'
             '<h2 id="preview-summary">预览结果（尚未写入）</h2>',
             table(["项", "值"], summary, caption="预览摘要", empty=""),
             _diff_table(evidence), "</section>",
             '<section class="block" aria-labelledby="preview-apply">'
             '<h2 id="preview-apply">确认写入（apply）</h2>',
             f'<form method="post" action="{html.escape(origin)}/config/write/'
             f'{html.escape(operation)}/apply" class="token">',
             _hidden("csrf", csrf), _hidden("plan_token", out.get("plan_token") or ""),
             _hidden("confirm", "true"),
             _apply_fields(operation, body, embed),
             '<div class="submit-row"><button type="submit">确认 apply（confirm）</button></div>',
             "</form>",
             '<p class="hint">apply 会校验签名 plan 与所有目标原始 revision；'
             '字段、包内容或任一目标字节变化都会要求重新预览。</p></section>',
             '<p class="hint"><a href="/config/write">← 回到配置写操作</a></p>']
    return page(f"预览 · {title}", "".join(parts), here="config-write")


def render_result(out: dict, *, operation: str) -> str:
    """Apply result page: what changed, warnings, or the refusal."""
    title = caps.OPERATIONS.get(operation, {}).get("title", operation)
    if not out.get("ok"):
        lines = list(out.get("errors") or ["写入未通过"])
        body = (warnings(lines, level=out.get("code") or "未通过")
                + '<p class="hint"><a href="/config/write">← 回到配置写操作（重新预览）</a></p>')
        return page(f"未写入 · {title}", body, here="config-write")
    evidence = out.get("evidence") or {}
    rows = [[html.escape(str(key)), html.escape(str(value))]
            for key, value in (
                ("目标", evidence.get("target")),
                ("摘要", evidence.get("summary")),
                ("重启级别", evidence.get("restart")),
                ("快照", evidence.get("snapshot")),
                ("revision_before", evidence.get("revision_before")),
                ("revision_after", evidence.get("revision_after")),
                ("saved_value", evidence.get("saved_value")),
                ("effective_value", evidence.get("effective_value")),
                ("restart_required", evidence.get("restart_required")),
                ("project", evidence.get("project")),
                ("mask", evidence.get("mask")),
                ("written", "、".join(str(x) for x in evidence.get("written") or []) or ""))
            if value not in (None, "")]
    body = [warnings(list(out.get("warnings") or [])),
            '<section class="block" aria-labelledby="apply-result">'
            '<h2 id="apply-result">已写入</h2>',
            table(["项", "值"], rows, caption="写入结果", empty="没有写入结果"),
            _diff_table(evidence), "</section>",
            '<p class="hint"><a href="/config/write">← 回到配置写操作</a></p>']
    return page(f"已写入 · {title}", "".join(body), here="config-write")


def render_upload(meta: dict, *, operation: str, csrf: str, origin: str) -> str:
    """Upload result page with a follow-up preview form bound to upload_id."""
    title = caps.OPERATIONS.get(operation, {}).get("title", operation)
    summary = table(
        ["项", "值"],
        [["上传 id", html.escape(str(meta.get("upload_id") or ""))],
         ["类型", html.escape(str(meta.get("kind") or ""))],
         ["文件名", html.escape(str(meta.get("label") or ""))],
         ["字节", str(meta.get("bytes") or 0)],
         ["sha256", html.escape(str(meta.get("sha256") or ""))],
         ["敏感", "是" if meta.get("sensitive") else "否"]],
        caption="暂存上传", empty="没有上传")
    specs = {s["name"]: s for s in caps.fields(operation)}
    flags = []
    for name in ("include_sensitive", "allow_legacy_v2",
                 "confirm_sensitive_overwrite", "confirm_credential_change"):
        if name in specs:
            flags.append(
                f'<label for="upload-{name}">{html.escape(specs[name]["label"])}</label>'
                f'<input id="upload-{name}" name="{name}" type="checkbox" value="true">')
    if operation == "ledger_import":
        flags.append('<label for="upload-repo">项目 owner/repo</label>'
                     '<input id="upload-repo" name="repo" type="text" autocomplete="off">')
    action = f"{origin}/config/write/{operation}/preview"
    body = [
        warnings(["上传已暂存；下一步预览只读，不会写入配置。"], level="暂存"),
        summary,
        '<section class="block" aria-labelledby="upload-preview">'
        '<h2 id="upload-preview">用这个暂存包预览</h2>',
        f'<form method="post" action="{html.escape(action)}" class="token">',
        _hidden("csrf", csrf), _hidden("upload_id", meta.get("upload_id") or ""),
        '<div class="grid">' + "".join(flags) + "</div>",
        '<div class="submit-row"><button type="submit">预览（preview）</button></div>',
        "</form></section>",
        '<p class="hint"><a href="/config/write">← 回到配置写操作</a></p>',
    ]
    return page(f"暂存上传 · {title}", "".join(body), here="config-write")


def render_error(title: str, code: str, errors: list[str], *, here: str = "config-write") -> str:
    body = (warnings(list(errors or [code or "请求未通过"]), level=code or "未通过")
            + '<p class="hint"><a href="/config/write">← 回到配置写操作</a></p>')
    return page(title, body, here=here)


__all__ = ["render_error", "render_preview", "render_result", "render_upload"]
