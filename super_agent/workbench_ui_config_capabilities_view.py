"""Capability registry table and port/conflict table for the config page."""
from __future__ import annotations

import html

from .workbench_ui_page import table, warnings

_STATUS_WORDS = {"writable": "可写", "guarded": "受保护写",
                 "code_readonly": "代码只读"}


def render(rows: list[dict], restart: dict | None = None) -> str:
    """Every capability's source, effective value, restart class and pending state."""
    restart = restart or {}
    pending = restart.get("restart_pending")
    pending_word = "未知" if pending is None else ("待重启" if pending else "无待重启")
    body = ["<h2>能力注册表（来源／有效值／重启级别／待重启）</h2>",
            f'<p class="hint">待重启状态：{html.escape(pending_word)}。'
            '注册表同时驱动页面表单、API 字段契约与导出。</p>']
    cells = []
    for row in rows or []:
        cells.append([
            html.escape(str(row.get("item") or "")),
            html.escape(str(row.get("operation") or "—")),
            html.escape(str(row.get("source") or "—")),
            html.escape(str(row.get("effective") or "—")),
            html.escape(str(row.get("restart_word") or row.get("restart") or "—")),
            html.escape("待重启" if row.get("pending_restart") else
                        ("未知" if row.get("pending_restart") is None else "否")),
            html.escape(_STATUS_WORDS.get(str(row.get("status") or ""),
                                           str(row.get("status") or ""))
                        + ("；" + str(row.get("note")) if row.get("note") else "")),
        ])
    body.append(table(["配置项", "操作", "来源", "当前有效值", "重启级别",
                       "待重启", "状态／说明"], cells,
                      caption="配置能力注册表", empty="没有能力项"))
    return "".join(body)


def ports(rows: list[dict]) -> str:
    """Port table: configured value, leg state, occupant and conflict class."""
    body = ["<h2>端口（P1，可写：engine_update）</h2>"]
    cells = []
    for row in rows or []:
        conflicts = "；".join(item.get("message", "") for item in row.get("conflicts") or [])
        note = conflicts or row.get("problem") or ""
        if row.get("pending_restart"):
            note = (note + "；" if note else "") + (
                f"待重启：当前进程仍占用旧端口 {row.get('bound_port')}")
        cells.append([
            html.escape(str(row.get("name") or "")),
            html.escape(str(row.get("key") or "")),
            str(row.get("value")),
            str(row.get("default")),
            "配置" if row.get("declared") else "默认",
            html.escape(str(row.get("host") or "")),
            "开" if row.get("enabled") else "关",
            html.escape(str(row.get("status") or "")),
            html.escape(str(row.get("occupant") or "")),
            html.escape(note or "—"),
        ])
    body.append(table(
        ["名称", "配置键", "当前值", "默认", "来源", "主机", "启用", "状态",
         "占用", "冲突/说明"], cells,
        caption="四个 loopback 端口（配置校验＋只读占用探测）", empty="没有端口"))
    body.append('<p class="hint">占用探测只读（TCP 握手），不杀进程；当前进程合法持有'
                '的端口不算外部冲突；重启前旧端口标为待重启；关闭腿不阻断但显示状态。</p>')
    return "".join(body)


__all__ = ["ports", "render"]
