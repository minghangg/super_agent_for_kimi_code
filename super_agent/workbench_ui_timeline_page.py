"""Markup for one issue's timeline (#152 A4).

Why a module of its own
-----------------------
``workbench_ui_page`` renders the deployment pages; a timeline is about one
issue and has its own three "empty" states. The backlog (A5) and the search (F1)
are two more subjects and live beside this one rather than inside it.

The three empty states are carried by markup, not only by colour, exactly as the
project pages do it:

* ``<section class="error" role="alert">`` — the read failed; the reason is
  printed and no count is shown;
* ``<p class="empty">`` — the read worked and there is nothing to show;
* a named 「0 条」 — the read worked and the answer really is zero, which is a
  fact and not the same thing as 「读不到」.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from .workbench_ui_page import kv, page, query_form, table, warnings
from .workbench_ui_projects_page import UNKNOWN, refusal

#: What a source column prints when that table could not be read at all.
NO_TABLE = "读不到"

#: What a source with no record for this issue prints. Spelled per source so the
#: routes case reads 「无路由记录」 — the phrase 硬判据 4 names — rather than a
#: generic 「无记录」 a reader cannot attribute to a source.
EMPTY_TEXT = {
    "routes": "无路由记录",
    "pm_frames": "无 PM 投帧记录",
    "release_frames": "无发布帧记录",
    "close_reconcile": "无对账记录",
    "assignments": "无交付记录",
}


def render_timeline(view: dict) -> str:
    """A4: one issue's event stream, plus which sources answered."""
    title = "时间线"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="timeline")
    body = [warnings(view.get("warnings") or [])]
    body.append(query_form("issue", "单号或 owner/repo#N", view.get("query"),
                           "查这张单"))
    body.append(_issue_switch(view))
    if view.get("problem"):
        body.append(f'<p class="empty">{html.escape(view["problem"])}</p>')
    if view.get("thread"):
        body.append(_thread_head(view))
    if view.get("events"):
        body.append(_event_table(view["events"]))
        if view.get("truncated"):
            body.append(f'<p class="hint">只显示最早的 {len(view["events"])} 条；'
                        f'另有 {view["truncated"]} 条未显示。</p>')
    body.append(_sources(view.get("sources") or []))
    return page(title, "".join(body), here="timeline")


def _issue_switch(view: dict) -> str:
    """When a bare number names two repositories, offer the pinned links."""
    threads = view.get("threads") or []
    if len(threads) < 2:
        return ""
    links = "".join(
        f'<li><a href="{html.escape(query_mod.timeline_href(thread))}">'
        f"{html.escape(thread)}</a></li>" for thread in threads)
    return f'<p class="hint">同一个号出现在多个仓库，点一个：</p><ul>{links}</ul>'


def _thread_head(view: dict) -> str:
    """The facts above the stream: which thread, and its GitHub page."""
    url = view.get("issue_url") or ""
    link = (f'<a href="{html.escape(url)}">{html.escape(view["thread"])}</a>'
            if url else html.escape(view["thread"]))
    return kv([("单", link), ("事件数", str(len(view["events"])))]) + (
        '<p class="hint">每条事件的时间戳都取自台账；交付时刻取 '
        "assignment.updated_at（台账不单独存交付时刻）。</p>")


def _event_table(events: list[dict]) -> str:
    rows = []
    for item in events:
        url = item.get("url") or ""
        if item.get("cid") is None:
            cid = f'<span class="none">{UNKNOWN}</span>'
        elif url:
            cid = f'<a href="{html.escape(url)}">{item["cid"]}</a>'
        else:
            cid = html.escape(str(item["cid"]))
        rows.append([html.escape(item["at_local"] or item["at"]),
                     html.escape(item["kind"]), cid,
                     html.escape(item["text"])])
    return table(["时间", "类型", "cid", "结果"], rows, caption="issue 事件流",
                 empty="无事件")


def _sources(sources: list[dict]) -> str:
    """One row per source: how many rows it gave, or why it could not be read.

    「0 次」 and 「无这一项」 are different answers, and a source that could not
    be read at all is neither — it is ``读不到`` with the reason beside it
    (硬判据 4).
    """
    if not sources:
        return ""
    rows = []
    for item in sources:
        if not item["ok"]:
            count = f'<span class="none">{NO_TABLE}</span>'
            note = item["problem"]
        elif item["count"] == 0:
            # Naming the source, not just "0": 硬判据 4 asks for 「无路由记录」,
            # not a blank cell and not a zero — the two read as opposite facts.
            word = EMPTY_TEXT.get(item["name"], "无记录")
            count = f'<span class="none">{html.escape(word)}</span>'
            note = "这张单在该来源里没有记录"
        else:
            count, note = str(item["count"]), ""
        rows.append([html.escape(item["label"]), count, html.escape(note)])
    return ("<h2>来源核对</h2>"
            + table(["来源", "条数", "说明"], rows, caption="时间线来源",
                    empty="无来源"))


__all__ = ["EMPTY_TEXT", "NO_TABLE", "render_timeline"]
