"""Markup for global search (#152 F1).

Why a module of its own
-----------------------
Search answers 「我记得有个 #124 的单，在哪」 over two files, and its two failure
modes are not the timeline's: a source that could not be read must state how many
lines it scanned, and "no match" must say that the local ledger simply does not
have it — the remote may well have it, and this page never asks the remote.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from .workbench_ui_page import page, query_form, table, warnings
from .workbench_ui_projects_page import UNKNOWN, refusal


def render_search(view: dict) -> str:
    """F1: what the local ledger knows about a number, a cid or a session key."""
    title = "搜索"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="search")
    body = [warnings(view.get("warnings") or [])]
    body.append(query_form("q", "单号／cid／会话键名", view.get("query"),
                           "搜索本地台账"))
    body.append('<p class="hint">只查本机的 index.json 与 ledger.jsonl，'
                "不发 GitHub 请求。</p>")
    body.append(_sources(view.get("sources") or []))
    matches = view.get("matches") or []
    if view.get("query") and not matches:
        body.append('<p class="empty">本地台账里没有匹配项。'
                    "这不等于远端没有：本页只查本机已有的数据。</p>")
    if matches:
        body.append(f'<p class="hint">按 {html.escape("／".join(view["axes"]))} 搜到 '
                    f'{len(matches)} 条；总数超出上限的部分已截断'
                    + (f"（另有 {view['truncated']} 条）" if view.get("truncated") else "")
                    + "。</p>")
        body.append(_match_table(matches))
    return page(title, "".join(body), here="search")


def _sources(sources: list[dict]) -> str:
    if not sources:
        return ""
    rows = [[html.escape(item["name"]), html.escape(item.get("label") or ""),
             ("读不到" if not item["ok"] else str(item["scanned"])),
             html.escape(item.get("problem") or "")]
            for item in sources]
    return table(["来源", "文件", "扫描条数", "说明"], rows, caption="搜索来源",
                 empty="无来源")


def _match_table(matches: list[dict]) -> str:
    rows = []
    for item in matches:
        thread = item.get("thread") or ""
        link = (f'<a href="{html.escape(query_mod.timeline_href(thread))}">'
                f"{html.escape(thread)}</a>" if thread else
                f'<span class="none">{UNKNOWN}</span>')
        rows.append([html.escape(item["at_local"] or item["at"]),
                     html.escape(_tables_of(item)), link,
                     html.escape("／".join(item["axes"])),
                     html.escape(item["excerpt"])])
    return table(["时间", "命中表（最新在前）", "thread", "命中轴", "摘要"], rows,
                 caption="搜索结果", empty="没有匹配项")


def _tables_of(item: dict) -> str:
    """Every table the issue matched in, the row's own one first.

    The API publishes ``tables``; printing only ``table`` here made the page and
    the JSON say different things about the same row (QA 7290584972). The row's
    own table leads because it is the one the time and the excerpt come from.
    """
    own = str(item.get("table") or "")
    others = [name for name in (item.get("tables") or []) if name != own]
    return "／".join([own] + others) if own else "／".join(others)


__all__ = ["render_search"]
