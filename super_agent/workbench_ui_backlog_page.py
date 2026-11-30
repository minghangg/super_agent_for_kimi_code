"""Markup for the backlog and stall view (#152 A5).

Why a module of its own
-----------------------
The backlog answers 「哪张单卡最久没人动」 — a per-project reading of *time*, not
of one issue — so it has its own two failure modes (an unreadable ledger, and a
project the ledger never mentions) and its own judgement (a stall is decided by
the last activity, never by when work began). Folding it into the timeline page
would put two subjects in one module and would make the stall rule look like a
property of the timeline.

The rule is printed, not implied: a column named 「最近活动」 sits beside 「建单」 so
a reader can see the two differ, and the hint names the four witnesses the page
takes the newest of.
"""
from __future__ import annotations

import html

from .workbench_ui_page import table, warnings
from .workbench_ui_projects_page import UNKNOWN, refusal


def render_backlog(view: dict) -> str:
    """A5: per project, the non-terminal assignments quiet the longest."""
    from .workbench_ui_page import page

    title = "积压"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="backlog")
    body = [warnings(view.get("warnings") or [])]
    index = view.get("index") or {}
    if not index.get("ok"):
        body.append(refusal(title, [index.get("problem") or "台账读不到"], hint=(
            "不显示计数：读不到台账不等于没有在飞单。")))
    else:
        body.append(
            f'<p class="hint">台账：{html.escape(index["path"] or "")}；'
            f'超过 {view["stall_after_s"] // 3600} 小时没有新活动算「停滞」。'
            "「最近活动」取 assignment.updated_at、route、帧、关单对账四者中最新的一个，"
            "不用建单时刻——建单十天、昨天还有评论的单不算停滞。</p>")
    for project in view.get("projects") or []:
        body.append(f'<h2>{html.escape(project["name"])} '
                    f'<span class="hint">{html.escape(project["repo"])}</span></h2>')
        body.append(_rows(project["rows"]))
    if view.get("unattributed"):
        body.append(warnings(
            [(f"{len(view['unattributed'])} 条 assignment 的 thread "
              "不指向任何已列项目（未计入上表）")], level="未归属"))
        body.append(_rows(view["unattributed"]))
    body.append('<p class="hint">按 project 分组，组内按静默时长从长到短；'
                "静默算不出来的排在最后，不当作停滞。</p>")
    return page(title, "".join(body), here="backlog")


def _rows(rows: list[dict]) -> str:
    cells = []
    for item in rows:
        idle = item.get("idle_s")
        quiet = (f'<span class="none">{UNKNOWN}</span>' if idle is None
                 else _hours(idle))
        mark = " <strong>停滞</strong>" if item.get("stalled") else ""
        cells.append([html.escape(item["thread"]), html.escape(item["role"]),
                      html.escape(item["status"]),
                      html.escape(item["last_activity"]) or UNKNOWN,
                      html.escape(item["last_activity_source"]),
                      quiet + mark,
                      html.escape(item["created_local"]) or UNKNOWN])
    return table(["thread", "role", "状态", "最近活动", "活动来源", "静默", "建单"],
                 cells, caption="积压 assignment",
                 empty="无记录：这个项目没有非终态 assignment")


def _hours(seconds: float) -> str:
    if seconds < 3600:
        return f"{seconds / 60:.0f} 分"
    return f"{seconds / 3600:.1f} 小时"


__all__ = ["render_backlog"]
