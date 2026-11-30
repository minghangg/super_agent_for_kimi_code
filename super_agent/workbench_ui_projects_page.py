"""Markup for the project views (#148), kept out of :mod:`workbench_ui_page`.

Why a separate module
---------------------
``workbench_ui_page`` was at 284 lines with three pages; the project table and
its detail page are a fourth subject with their own rules — a red refusal box
for an unreadable ledger, 「无记录」 for a project the ledger has never seen, and
「—」 for a count nobody could compute. Folding that in would have taken the file
past 300 lines with two subjects inside it, which is the split the charter asks
for rather than a fragment.

Every value is escaped here, and the difference between the three "empty" states
is carried by markup, not only by colour:

* ``<section class="error" role="alert">`` — the read failed; the reason is
  printed and **no number is shown**;
* ``<p class="empty">`` — the read worked and there is nothing to list;
* ``<td class="none">—</td>`` — this cell could not be counted.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from .workbench_ui_page import kv, page, table, warnings

#: The stage columns of A3, in the order :data:`workbench_ui_projects.STAGES`
#: defines them; the label is what the page prints.
STAGE_COLUMNS = ("working", "等 QA", "等需求", "待关单")

#: What a cell shows when the value could not be computed. Never ``0``.
UNKNOWN = "—"


def refusal(title: str, lines: list[str], *, hint: str = "") -> str:
    """The red box: a read that failed, with its reason and no numbers."""
    items = "".join(f"<li>{html.escape(line)}</li>" for line in (lines or ["读取失败"]))
    note = f"<p>{html.escape(hint)}</p>" if hint else ""
    return (f'<section class="error" role="alert" aria-labelledby="read-error">'
            f'<h2 id="read-error">读取失败，不显示计数</h2>'
            f"<ul>{items}</ul>{note}</section>")


def render_projects(view: dict) -> str:
    """The project list: one row per configured project (A1 + A3)."""
    title = "项目"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])), here="projects")
    body = [warnings(view.get("warnings") or [])]
    ledger = view["ledger"]
    if not ledger["ok"]:
        body.append(refusal(title, [ledger["problem"]], hint=(
            "计数一律显示「—」：读不到台账不等于没有在飞单。"
            "修好后刷新本页即可，服务不用重启。")))
    else:
        body.append(f'<p class="hint">台账：{html.escape(ledger["path"])}'
                    f'（{ledger["total"]} 条 assignment）</p>')
    listed = view["listed"]
    if not listed["ok"]:
        body.append(refusal(title, [listed["problem"]], hint=(
            "没有项目表就无法列出项目；这不是「0 个项目」。")))
    body.append(table(
        ["项目", "repo", "mode", "在飞 assignment", *STAGE_COLUMNS, "其他在飞",
         "记录总数", "最近活动"],
        [_summary_cells(row) for row in view["projects"]],
        caption="项目与阶段分布",
        empty="allowlist 里没有项目"))
    body.append('<p class="hint">「在飞」按 assignment 计，含 worker 与 QA；'
                '与引擎 health.json 的 active_assignments 同一口径。'
                '「其他在飞」是 blocked／waiting_person／queued／waiting_release。</p>')
    if ledger["ok"] and view["unattributed"]:
        body.append(warnings(
            [(f"{view['unattributed']} 条 assignment 的 thread "
              "不指向任何已列项目（未计入上表）")], level="未归属"))
    body.append("<h2>点进项目</h2>")
    body.append(_project_links(view["projects"]))
    return page(title, "".join(body), here="projects")


def _project_links(rows: list[dict]) -> str:
    """One link per project; the list is empty only when the allowlist is."""
    items = []
    for row in rows:
        href = html.escape(query_mod.project_href(row["name"]))
        items.append(f'<li><a href="{href}">{html.escape(row["name"])}</a>'
                     f' — {html.escape(row["repo"])}</li>')
    return f"<ul>{''.join(items)}</ul>" if items else '<p class="empty">没有项目可点</p>'


def _summary_cells(row: dict) -> list[str]:
    """One table row; an uncountable value is 「—」, never ``0``."""
    stages = [row["stages"].get(label) for label in STAGE_COLUMNS]
    return [
        html.escape(row["name"]),
        html.escape(row["repo"]),
        html.escape(row["mode"]),
        _count(row["in_flight"]),
        *(_count(value) for value in stages),
        _count(row["other"]),
        _records(row),
        html.escape(row["last_activity"]) or f'<span class="none">{UNKNOWN}</span>',
    ]


def _count(value) -> str:
    if value is None:
        return f'<span class="none">{UNKNOWN}</span>'
    return str(int(value))


def _records(row: dict) -> str:
    """``无记录`` for a project the ledger has never mentioned, else the count."""
    if row["total"] is None:
        return f'<span class="none">{UNKNOWN}</span>'
    if row["no_records"]:
        return '<span class="none">无记录</span>'
    return str(int(row["total"]))


def render_project(view: dict, name: str) -> str:
    """One project: its in-flight assignments (A2) and the closed ones (folded)."""
    title = f"项目 {name}"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="projects")
    body = [warnings(view.get("warnings") or [])]
    ledger = view["ledger"]
    if not ledger["ok"]:
        body.append(refusal(title, [ledger["problem"]], hint=(
            "列表为空不代表没有在飞单：台账读不到。")))
    project = view["project"]
    body.append(kv([
        ("项目", project["name"]),
        ("repo", project["repo"]),
        ("cwd", project["cwd"]),
        ("mode", project["mode"]),
        ("creation_mode", project["creation_mode"]),
        ("at_mode", "是" if project["at_mode"] else "否"),
        ("allowlist 里登记的 issue", str(project["declared_issues"])),
        ("在飞 assignment", _count(project["in_flight"])),
        ("最近活动", project["last_activity"] or UNKNOWN),
    ]))
    body.append("<h2>在飞（非终态）</h2>")
    if not ledger["ok"]:
        body.append('<p class="empty">台账读不到，无法列出（不是「没有」）。</p>')
    elif not view["active"]:
        body.append('<p class="empty">无记录：这个项目当前没有非终态 assignment。</p>')
    else:
        body.append(_assignment_table(view["active"], caption="在飞 assignment"))
    body.append("<h2>已结束（completed／cancelled）</h2>")
    body.append(f'<p class="hint">共 {len(view["terminal"])} 条，按最近活动排序，'
                "默认折叠在本页末尾。</p>")
    if view["terminal"]:
        body.append(_assignment_table(view["terminal"][:FOLD_LIMIT],
                                      caption="已结束 assignment"))
        if len(view["terminal"]) > FOLD_LIMIT:
            body.append(f'<p class="hint">只显示最近 {FOLD_LIMIT} 条；'
                        f'另有 {len(view["terminal"]) - FOLD_LIMIT} 条未显示。</p>')
    else:
        body.append('<p class="empty">无记录：这个项目还没有已结束的 assignment。</p>')
    if view["unknown_state"]:
        body.append(warnings(
            [(f"{len(view['unknown_state'])} 条 assignment 的状态不在引擎的"
              "已知集合里（未计入在飞，也未计入已结束）")], level="未知状态"))
        body.append(_assignment_table(view["unknown_state"], caption="未知状态 assignment"))
    body.append('<p class="hint"><a href="/projects">← 回到项目列表</a></p>')
    return page(title, "".join(body), here="projects")


#: How many closed assignments a detail page prints. The page is a reading aid,
#: not an export: a project with 149 closed rows would bury the live ones.
FOLD_LIMIT = 20


def _assignment_table(rows: list[dict], *, caption: str) -> str:
    """One assignment per row, with its thread linking into the timeline (#152).

    The thread is the link because that is the entry point the issue asks for
    (「时间线从项目视图点进去」): a reader who sees a stuck row wants its history,
    and the encoded href is what makes the ``#`` survive the trip
    (:func:`workbench_ui_query.timeline_href`).
    """
    cells = [[html.escape(rec["id"]), html.escape(rec["role"]),
              html.escape(rec["status"]),
              f'<code>{html.escape(rec["session_key"])}</code>'
              if rec["session_key"] else '<span class="none">未绑定会话</span>',
              _thread_cell(rec["thread"]),
              html.escape(_local(rec["updated_at"]))]
             for rec in rows]
    return table(["assignment", "role", "状态", "session_key", "thread", "更新"],
                  cells, caption=caption, empty="无记录")


def _thread_cell(thread: str) -> str:
    """The thread, linked to its timeline; plain text when it names no thread.

    A record whose ``thread`` is empty (or a legacy bare number) gets no link: a
    link that resolves to 「既不是单号」 is worse than no link, which is the P0 the
    QA return measured on every one of these.
    """
    from . import issuekey
    from . import workbench_ui_query as query_mod

    text = html.escape(thread)
    _, number = issuekey.split_key(thread)
    if number is None:
        return text
    return f'<a href="{html.escape(query_mod.timeline_href(thread))}">{text}</a>'


def _local(stamp: str) -> str:
    from . import timefmt

    return timefmt.local(stamp)


__all__ = ["FOLD_LIMIT", "STAGE_COLUMNS", "UNKNOWN", "refusal", "render_project",
           "render_projects"]
