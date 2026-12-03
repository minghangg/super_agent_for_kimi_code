"""The configuration page's rule-layer section: two roots, and what they mean (#179).

Why this module exists
----------------------
The read it prints is :func:`super_agent.workbench_config_charter.layer_view` — the
same answer the read-only ``charter_layers_view`` operation returns — and the
section is one subject: 「改这两个根会改变哪些会话读到什么」. It lives here rather
than inside :mod:`super_agent.workbench_ui_config_page` because #179 pushed that
module past the 300-logic-line target, and because this section is read by two
surfaces (the page, and the tests that pin the operation) where the rest of the
page is read by one.

Nothing here writes and nothing here decides a layer.
"""
from __future__ import annotations

import html
from pathlib import Path

from .workbench_ui_page import kv, table


def view(doc: dict, root) -> dict:
    """The layer answer the page prints, from the module that owns the rules.

    A one-line delegation on purpose: the answer is
    :func:`super_agent.workbench_config_charter.layer_view`'s, and a second
    computation is the 「two answers about what a role reads」 this feature exists
    to prevent. It lives here so the page imports the *section* it renders rather
    than reaching into the write side for a read.
    """
    from . import workbench_config_charter as charter_ops

    return charter_ops.layer_view(root, doc)


def render(data: dict) -> str:
    """The section: the two roots, each layer's files, and every role's order.

    ``data`` is the page's view dict; ``layers`` is
    :func:`super_agent.workbench_config_charter.layer_view`'s answer. An absent
    answer prints the reason a page always prints for an absent section — never
    an empty body that reads as "there are no rules".
    """
    view = data.get("layers") or {}
    if not view:
        return ('<h2>规则分层（L1／L2，只读）</h2>'
                '<p class="hint">没有层信息：配置读不出时不显示空表。</p>')
    body = ["<h2>规则分层（L1／L2，只读）</h2>"]
    body.append(kv([("工作仓层根", view.get("repo_root") or "（未配置）"),
                    ("项目层根", view.get("project_root") or "（未配置）")]))
    files = view.get("layer_files") or {}
    body.append(table(
        ["层", "文件"],
        [[html.escape(str(layer)),
          html.escape("、".join(names) or "（目录里没有 .md）")]
         for layer, names in files.items()],
        caption="可见的层根内容", empty="两层都未配置"))
    rows = []
    for row in view.get("rows") or []:
        order = [Path(path).name if path else "—" for path in row.get("files") or []]
        rows.append([html.escape(str(row.get("name") or "")),
                     str(row.get("layers") or 0),
                     html.escape(" → ".join(order) or "—"),
                     html.escape(row.get("problem") or "—")])
    body.append(table(
        ["预演会话", "层数", "读取顺序（contract → baseline → 工作仓 → 项目）", "问题"],
        rows, caption="每类角色读哪几个文件", empty="没有可预演的会话名"))
    body.append('<p class="hint">全局层随包分发（git 更新），不进导出包、不经导入写。'
                '改根用 L1／L2 两个表单。</p>')
    body.append(inventory(view.get("inventory") or []))
    body.append(_checklist(view.get("migration") or []))
    return "".join(body)


def inventory(rows: list) -> str:
    """判据 3: the twelve configuration items, each with the operations behind it.

    Printed from :mod:`super_agent.workbench_config_inventory`, which generates the
    table from the live planner list — a typed table would say "covered" about an
    operation that was renamed (QA P1-5).
    """
    if not rows:
        return ""
    marks = {"covered": "已覆盖", "read_only": "只读覆盖", "gap": "缺口"}
    return table(
        ["配置项", "对应操作", "状态", "说明"],
        [[html.escape(str(row["item"])),
          html.escape("、".join(row["operations"]) or "—"),
          html.escape(marks.get(row["status"], row["status"])),
          html.escape(str(row.get("note") or "—"))] for row in rows],
        caption="配置清单核对表（判据 3）", empty="")


def _checklist(rows: list) -> str:
    """#179 第 4 项: what this machine still needs after a package landed here.

    Printed only when there is something to say — an empty table reads as
    "nothing to check", which is a different claim from "no import has run yet".
    """
    if not rows:
        return ""
    return table(
        ["迁移项", "当前值", "状态", "说明"],
        [[html.escape(str(row.get("item") or "")),
          html.escape(str(row.get("value") or "")),
          "可" if row.get("state") == "ok" else "需处理",
          html.escape(str(row.get("note") or "—"))] for row in rows],
        caption="迁移检查单（导入后按本机实际核对）", empty="")


__all__ = ["inventory", "render", "view"]
