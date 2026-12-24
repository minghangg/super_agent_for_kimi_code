"""``/migration``: browser surface for persistent migration jobs (V4 §7)."""
from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import parse_qs

from . import migration_jobs as jobs
from .workbench_ui_page import page, table, warnings

QUERY_HELP = ("一键＝源机与目标操作面各确认一次；跨机传输由用户经可信通道把包"
              "放入目标机 incoming 目录。preview 未写入 source/target，confirm 后"
              "启动独立 worker。")


def _selected(jobs_rows: list[dict], query: str) -> dict | None:
    wanted = (parse_qs(query or "").get("job") or [""])[0]
    if wanted:
        for row in jobs_rows:
            if str(row.get("job_id") or "") == wanted:
                return row
    return jobs_rows[0] if jobs_rows else None


def view(insp: dict, query: str = "", *, csrf: str = "", origin: str = "",
         runtime_root=None) -> dict:
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp.get("errors") or []),
                "warnings": list(insp.get("warnings") or [])}
    from . import workbench_ui_config as config_mod

    ev = insp.get("evidence") or {}
    root = Path(str(ev.get("root") or ""))
    cfg = Path(str(ev.get("config_path") or (root / "config" / "agent.json")))
    doc, problem = config_mod.document(cfg)
    rows = jobs.list_jobs(root, runtime_root=runtime_root)
    packages = jobs.list_packages(root)
    receipt = jobs.read_receipt(root, doc, runtime_root=runtime_root)
    selected = _selected(rows, query)
    return {"ok": True, "root": root, "document_problem": problem,
            "warnings": list(insp.get("warnings") or []),
            "jobs": rows, "selected": selected, "receipt": receipt,
            "packages": packages, "csrf_value": csrf, "origin": origin,
            "query_command": (jobs.query_command(root, selected.get("job_id"))
                              if selected and selected.get("job_id") else "")}


def _job_rows(rows: list[dict]) -> list[list[str]]:
    out = []
    for row in rows:
        jid = str(row.get("job_id") or "")
        link = f'<a href="/migration?job={html.escape(jid)}">{html.escape(jid)}</a>'
        out.append([link, html.escape(str(row.get("kind") or "")),
                    html.escape(str(row.get("state") or "")),
                    html.escape(str(row.get("plan_hash") or "")[:16]),
                    html.escape(str(row.get("package_hash") or "")[:24]),
                    html.escape(str(row.get("error") or row.get("code") or "")[:120])])
    return out


def _receipt_html(receipt: dict) -> str:
    if not receipt:
        return ""
    post = receipt.get("postcheck") or {}
    rows = [["job_id", html.escape(str(receipt.get("job_id") or ""))],
            ["state", html.escape(str(receipt.get("state") or ""))],
            ["package_hash", html.escape(str(receipt.get("package_hash") or ""))],
            ["目标页面", html.escape(str(receipt.get("target_page_url") or ""))],
            ["postcheck", html.escape("通过" if post.get("ok") else "未通过")],
            ["只读副本", "是（目标页面只读，不回写 controller）"]]
    return ('<section class="block" aria-labelledby="migration-receipt">'
            '<h2 id="migration-receipt">完成回执（completion receipt）</h2>'
            + table(["项", "值"], rows, caption="迁移完成回执", empty="")
            + "</section>")


def _form(kind: str, csrf: str, origin: str, *, packages=()) -> str:
    title = {"export": "源机导出（full export）",
             "restore": "bootstrap 页面恢复到空/新 target",
             "clone": "同机新根/remap 迁移"}[kind]
    action = f"{origin}/migration/preview"
    parts = [
        f'<section class="block" aria-labelledby="migration-{kind}">',
        f'<h2 id="migration-{kind}">{html.escape(title)}</h2>',
        f'<form method="post" action="{html.escape(action)}" class="token">',
        f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">',
        f'<input type="hidden" name="kind" value="{kind}">',
    ]
    if kind == "restore":
        options = "".join(
            f'<option value="{html.escape(str(p["label"]))}">'
            f'{html.escape(str(p["label"]))}</option>' for p in packages)
        parts.append('<label for="migration-package">incoming/backups 迁移包</label>'
                     f'<select id="migration-package" name="package">'
                     f'<option value="">（选择包）</option>{options}</select>'
                     '<label for="migration-target">目标根（空或不存在）</label>'
                     '<input id="migration-target" name="target" type="text" required>')
    elif kind == "clone":
        parts.append('<label for="migration-target">新目标根（空或不存在）</label>'
                     '<input id="migration-target" name="target" type="text" required>')
    else:
        parts.append('<p class="hint">源根＝当前 controller 根；worker 会先停止源引擎'
                     '再生成并校验完整迁移包。</p>')
    if kind in ("restore", "clone"):
        parts.append(
            '<label for="migration-remaps">remap（每行 key=value，如 '
            'alpha.cwd=/new/alpha 或 allowlist=/path/allow.json）</label>'
            '<textarea id="migration-remaps" name="remaps" rows="3"></textarea>'
            '<label for="migration-session">session_root（可选）</label>'
            '<input id="migration-session" name="session_root" type="text">')
    if kind in ("export", "restore", "clone"):
        parts.append(
            '<label for="migration-history">history_days</label>'
            '<input id="migration-history" name="history_days" type="text" value="30">'
            '<label for="migration-artifact">artifact_days</label>'
            '<input id="migration-artifact" name="artifact_days" type="text" value="7">'
            '<label><input type="checkbox" name="include_sensitive" value="true"> '
            '包含敏感内容（auth / 密码哈希）</label>')
    parts.append('<div class="submit-row"><button type="submit">预览（preview）</button>'
                 '</div></form></section>')
    return "".join(parts)


def render(data: dict) -> str:
    if not data.get("ok"):
        return page("迁移任务",
                    warnings(list(data.get("errors") or ["无法读取迁移状态"]),
                             level="未能读取"), here="migration")
    body = [warnings(data.get("warnings") or [])]
    if data.get("document_problem"):
        body.append(warnings([data["document_problem"]], level="配置"))
    body.append(f'<p class="hint">{html.escape(QUERY_HELP)}</p>')
    body.append(_receipt_html(data.get("receipt") or {}))
    jobs_rows = data.get("jobs") or []
    body.append("<h2>迁移任务（controller 权威状态）</h2>")
    body.append(table(["job_id", "类型", "状态", "plan_hash", "package_hash",
                       "错误"], _job_rows(jobs_rows),
                      caption="迁移任务列表", empty="还没有迁移任务"))
    selected = data.get("selected")
    if selected:
        body.append(
            '<section class="block" aria-labelledby="migration-selected">'
            '<h2 id="migration-selected">任务详情（只读）</h2>'
            f'<p class="hint">CLI 查询：<code>{html.escape(data.get("query_command") or "")}'
            '</code></p>'
            + table(["项", "值"], [
                ["job_id", html.escape(str(selected.get("job_id") or ""))],
                ["state", html.escape(str(selected.get("state") or ""))],
                ["plan_hash", html.escape(str(selected.get("plan_hash") or ""))],
                ["package_hash", html.escape(str(selected.get("package_hash") or ""))],
                ["package_ref", html.escape(str(selected.get("package_ref") or ""))],
                ["source", html.escape(str(selected.get("source_label") or ""))],
                ["target", html.escape(str(selected.get("target_label") or ""))],
                ["error", html.escape(str(selected.get("error") or ""))],
                ["manual_needed", "是" if selected.get("manual_needed") else "否"]],
                caption="选中任务", empty="")
            + "</section>")
    body.append(_form("export", str(data.get("csrf_value") or ""),
                      str(data.get("origin") or "")))
    body.append(_form("restore", str(data.get("csrf_value") or ""),
                      str(data.get("origin") or ""),
                      packages=data.get("packages") or []))
    body.append(_form("clone", str(data.get("csrf_value") or ""),
                      str(data.get("origin") or "")))
    body.append(
        '<p class="hint">目标页面只读取 target 运行态根中的最终 completion receipt；'
        '页面可访问不等于迁移成功，状态以 controller 的 status.json 为准。</p>')
    return page("迁移任务", "".join(body), here="migration")


def render_preview(out: dict, *, csrf: str, origin: str) -> str:
    ev = out.get("evidence") or {}
    rows = [["job_id", html.escape(str(ev.get("job_id") or ""))],
            ["类型", html.escape(str(ev.get("kind") or ""))],
            ["plan_hash", html.escape(str(ev.get("plan_hash") or ""))],
            ["package_hash", html.escape(str(ev.get("package_hash") or ""))],
            ["source", html.escape(str(ev.get("source_label") or ""))],
            ["target", html.escape(str(ev.get("target_label") or ""))],
            ["retention", html.escape(str(ev.get("retention") or {}))],
            ["remap", html.escape(str(ev.get("remaps") or {}))],
            ["include_sensitive", "是" if ev.get("include_sensitive") else "否"]]
    conflicts = ev.get("conflicts") or []
    unresolved = ev.get("unresolved") or []
    rewritten = ev.get("rewritten_files") or []
    body = [
        warnings(list(out.get("warnings") or [])),
        '<section class="block" aria-labelledby="migration-preview">'
        '<h2 id="migration-preview">预览结果（尚未执行）</h2>'
        + table(["项", "值"], rows, caption="迁移预览", empty="")
        + table(["冲突"], [[html.escape(str(row.get("path") or row.get("reason") or ""))]
                         for row in conflicts],
                caption="conflicts", empty="没有冲突")
        + table(["unresolved"], [[html.escape(str(row))] for row in unresolved],
                caption="unresolved", empty="没有未解析绑定")
        + table(["rewritten_files"], [[html.escape(str(row))] for row in rewritten],
                caption="rewritten_files", empty="没有重写文档")
        + f'<p class="hint">CLI 查询：<code>{html.escape(str(ev.get("query_command") or ""))}'
        '</code></p>',
        f'<form method="post" action="{html.escape(origin)}/migration/confirm" '
        'class="token">',
        f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">',
        f'<input type="hidden" name="job_id" value="{html.escape(str(ev.get("job_id") or ""))}">',
        f'<input type="hidden" name="plan_token" value="{html.escape(str(ev.get("plan_token") or ""))}">',
        '<div class="submit-row"><button type="submit">确认并启动 worker（confirm）'
        '</button></div></form></section>',
        '<p class="hint"><a href="/migration">← 回到迁移任务</a></p>',
    ]
    return page("迁移预览 · safkc 工作台", "".join(body), here="migration")


def render_confirm(out: dict) -> str:
    ev = out.get("evidence") or {}
    body = [
        '<section class="block" aria-labelledby="migration-confirm">'
        '<h2 id="migration-confirm">任务已确认</h2>'
        + table(["项", "值"], [
            ["job_id", html.escape(str(ev.get("job_id") or ""))],
            ["state", html.escape(str(ev.get("state") or ""))],
            ["plan_hash", html.escape(str(ev.get("plan_hash") or ""))],
            ["worker_pid", html.escape(str(ev.get("worker_pid") or ""))],
            ["CLI 查询", html.escape(str(ev.get("query_command") or ""))]],
            caption="任务确认", empty="")
        + "</section>",
        '<p class="hint">源页面在源引擎停止后不可访问；请用上面的 CLI 命令读取'
        ' controller 权威状态。bootstrap 页面在恢复期间可继续 GET。</p>',
        '<p class="hint"><a href="/migration">← 查看迁移任务</a></p>',
    ]
    return page("迁移已确认 · safkc 工作台", "".join(body), here="migration")


def render_error(title: str, code: str, errors: list[str]) -> str:
    body = (warnings(list(errors or [code or "请求未通过"]), level=code or "未通过")
            + '<p class="hint"><a href="/migration">← 回到迁移任务</a></p>')
    return page(title, body, here="migration")


__all__ = ["render", "render_confirm", "render_error", "render_preview", "view"]
