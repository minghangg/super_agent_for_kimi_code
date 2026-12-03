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
* a ``td`` marked ``none`` with an em dash — this cell could not be counted.
  The rule is ``.none`` for any element, not a ``td``-scoped one: the same marker
  is printed inside a ``span`` where a cell holds a link, and a tagged selector
  would miss it.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from . import workbench_ui_question_badge as question_badge
from .workbench_ui_page import kv, page, table, warnings
from .workbench_ui_project_extra import DAYS_KEY, HOLD_LABEL
from .workbench_ui_shell import UNKNOWN, refusal
from .workbench_ui_timeline import comment_url

#: The stage columns of A3, in the order :data:`workbench_ui_projects.STAGES`
#: defines them; the label is what the page prints.
STAGE_COLUMNS = ("working", "等 QA", "等需求", "待关单")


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
                '「其他在飞」是 blocked／waiting_person／queued／waiting_release。'
                '已关单的行即使状态没变也不再计入在飞：关单时写 '
                '<code>archived_at</code>，那是「生命周期已结束」，与「会话已归档」'
                '（会话服务里还能不能投递）是两回事——手工归档会话不会写这个字段。</p>')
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
    """One project: work in hand, leftovers and recent closes (#148 + #178)."""
    title = f"项目 {name}"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="projects", project=name)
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
        ("问卷待答", _question_count(view.get("questions"))),
        ("最近活动", project["last_activity"] or UNKNOWN),
    ]))
    body.append(question_badge.section(view.get("questions")))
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
    body.extend(_extra_sections(view))
    body.append('<p class="hint"><a href="/projects">← 回到项目列表</a></p>')
    return page(title, "".join(body), here="projects", project=name)


def _extra_sections(view: dict) -> list[str]:
    """The #178 half, rendered only when the view carries it.

    A dict from :func:`workbench_ui_projects.detail` alone has no ``work`` key,
    and the #148 tests render exactly that: an absent key means "this page was
    asked for the assignment view only", not "the grouping failed". Answering
    ``[]`` keeps the two subjects separable without a second page.
    """
    if "work" not in view:
        return []
    out = [f'<p class="hint">遗留判据：{_judgement(view)}</p>']
    for note in view.get("notes") or []:
        out.append(f'<p class="hint">{html.escape(note)}</p>')
    out.append("<h2>工作单（在飞）</h2>")
    out.append(_work_table(view.get("work") or []))
    out.append("<h2>遗留单</h2>")
    out.append(_leftover_table(view))
    out.append("<h2>近期已关（近 "
               f'{int(view.get("recent_days") or 0)} 天）</h2>')
    out.append(_closed_table(view))
    out.append("<h2>状态时间线</h2>")
    out.append(_timeline_table(view.get("timeline") or []))
    return out


def _judgement(view: dict) -> str:
    """The rule in words, with the deployment's own N in it."""
    return (f"挂起（{HOLD_LABEL}）∨ 最近一次活动超过 {view['days']} 天"
            f"（config/workbench_ui.json 的 {DAYS_KEY}）∨ L3 欠账。"
            "三者任一成立即列入，表内分别标出是哪一条。")


def _days_cell(value) -> str:
    """An age in days, or 「—」 when it could not be computed."""
    if value is None:
        return f'<span class="none">{UNKNOWN}</span>'
    return f"{value:.1f} 天"


def _work_table(rows: list[dict]) -> str:
    if not rows:
        return '<p class="empty">无记录：这个项目当前没有非终态 assignment。</p>'
    cells = [[html.escape(row["thread"]), html.escape(row["role"]),
              html.escape(row["state_label"]),
              f'<code>{html.escape(row["session_key"])}</code>'
              if row["session_key"] else '<span class="none">未绑定会话</span>',
              html.escape(row["updated_local"]), _days_cell(row["idle_days"])]
             for row in rows]
    return table(["thread", "role", "阶段", "在谁手上", "最近活动", "停留"],
                 cells, caption="工作单", empty="无记录")


def _leftover_table(view: dict) -> str:
    """Held / quiet / owed, with the trigger named per row."""
    labels = view.get("held") or {}
    if not labels.get("ok"):
        return refusal("遗留单", [labels.get("problem") or "标签缓存读不到"], hint=(
            "挂起一列不可知（不等于 0%）；按「最近活动超过 N 天」仍能判定，"
            "但「有没有挂起单」这一项无法回答。"))
    rows = view.get("leftovers") or []
    if not rows:
        return (f'<p class="empty">无记录：没有挂起单，也没有超过 '
                f"{view['days']} 天没动的单。</p>")
    cells = [[html.escape(row["thread"]), html.escape(row["title"]) or UNKNOWN,
              "是" if row["held"] else "否", _days_cell(row["idle_days"]),
              html.escape(row["last"]["kind"]) or UNKNOWN,
              html.escape(row["last"]["at_local"]) or UNKNOWN]
             for row in rows]
    return table(["thread", "标题", "挂起", "静默", "最近事件", "时间"], cells,
                 caption="遗留单", empty="无记录")


def _closed_table(view: dict) -> str:
    rows = view.get("closed") or []
    if not rows:
        return (f'<p class="empty">无记录：近 {view["recent_days"]} 天没有关单。'
                "</p>")
    cells = []
    for row in rows:
        url = comment_url(row["thread"], row["cid"]) if row["cid"] else ""
        cid = (f'<a href="{html.escape(url)}">{row["cid"]}</a>' if url
               else '<span class="none">台账未记录关单评论</span>')
        cells.append([html.escape(row["thread"]), html.escape(row["closed_local"]),
                      cid])
    return table(["thread", "关单时间", "裁决 cid"], cells, caption="近期已关",
                 empty="无记录")


def _timeline_table(rows: list[dict]) -> str:
    if not rows:
        return '<p class="empty">无记录：这个项目还没有可读出的事件。</p>'
    cells = [[html.escape(row["thread"]), html.escape(row["group"]),
              html.escape(row["kind"]) or UNKNOWN,
              html.escape(row["text"]) or UNKNOWN,
              html.escape(row["at_local"]) or UNKNOWN]
             for row in rows]
    return table(["thread", "分组", "最近事件", "说明", "时间"], cells,
                 caption="状态时间线", empty="无记录")


#: How many closed assignments a detail page prints. The page is a reading aid,
#: not an export: a project with 149 closed rows would bury the live ones.
FOLD_LIMIT = 20


def _question_count(found) -> str:
    """This project's pending questions, or 「—」 when the half is absent."""
    if not isinstance(found, dict) or not found.get("ok"):
        return f'<span class="none">{UNKNOWN}</span>'
    return str(int(found.get("pending") or 0))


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