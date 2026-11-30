"""Markup for ``/events`` (#153 F2).

Why a module of its own
-----------------------
:mod:`super_agent.workbench_ui_events` decides what the stream holds; this decides
what a person sees. The split matters here more than usual: the page's first
sentence is a **promise about behaviour** (「只读视图，不触发任何动作」, the
discipline #153 cites from ``admin_api.py:1269``), and a promise buried in a view
function is one a later edit to the markup can contradict without noticing.

Three rules decide the markup.

**The reading sentence comes before the table.** A reader who scrolls to the rows
first never learns that this page cannot act. It sits above the filter, in the
same class the health page uses for explanations.

**What was skipped is shown, not implied.** ``bad_lines`` and ``capped`` are
printed beside the count: a table of 100 rows cut from a 2.4 MB rotation looks
complete, and 判据 2 is exactly about the reader knowing it was not read whole.

**Refusals keep their numbers off the page.** An unknown filter is a red box with
the legal set and no table — the same shape as the health page's 「读取失败，不显示
任何数字」, because "no rows match" and "that filter is not a thing" must not look
alike.
"""
from __future__ import annotations

import html

from .workbench_ui_events import FILTERS, NO_DETAIL
from .workbench_ui_page import human_bytes, page, table, warnings
from .workbench_ui_projects_page import refusal

#: The URL of this page, for the filter links. One constant so the anchors cannot
#: drift from the registry row.
PAGE_PATH = "/events"

#: The sentence the dispatch requires on any read-only surface.
READ_ONLY_NOTE = ("只读视图：本页只读 events.jsonl（含 .1／.2 轮转件），"
                  "GET 不触发任何动作，也不写入、轮转或清理任何文件。")


def render_events(view: dict) -> str:
    """F2: the newest events, the four published filters, and what was skipped."""
    title = "事件流"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="events")
    body = [warnings(view.get("warnings") or [])]
    body.append(f'<p class="hint">{html.escape(READ_ONLY_NOTE)}</p>')
    body.append(_filters(view))
    if view.get("code") == "filter_unknown":
        body.append(refusal(title, [str(view.get("problem") or "")],
                            hint="过滤项按名字选，不接受任意表达式。"))
        return page(title, "".join(body), here="events")
    if not view.get("found"):
        body.append(_missing(view))
        return page(title, "".join(body), here="events")
    if view.get("code") == "events_unreadable":
        body.append(_unreadable(view))
        return page(title, "".join(body), here="events")
    body.append(_source(view))
    rows = view.get("rows") or []
    if not rows and not view.get("filter"):
        # Third state (QA 7292045188 P1-1): an existing stream holding no rows.
        # 「未找到」 is the file being absent, 「读取失败」 is the file being
        # unreadable, and this is neither — saying nothing here left the reader
        # unable to tell an empty log from a broken page.
        body.append(_empty(view))
        return page(title, "".join(body), here="events")
    if view.get("filter") and not rows:
        body.append('<p class="empty">这个类型在最近扫描到的 '
                    f'{html.escape(str(view.get("scanned") or 0))} 条事件里没有出现。'
                    "这不是「引擎从未发过这类事件」：只扫了文件末尾。</p>")
    if rows:
        body.append(_table(rows))
    body.append(_counts(view))
    return page(title, "".join(body), here="events")


def _unreadable(view: dict) -> str:
    """A file that exists and cannot be read: red, with the reason and no count.

    ``role="alert"`` and no number on purpose — this is the state the first
    version rendered as 「没有记录」, which is the one answer it must never give
    (QA 7292045188 P0).
    """
    return (f'<section class="error" role="alert" aria-labelledby="events-unreadable">'
            f'<h2 id="events-unreadable">读取失败，不显示任何计数</h2>'
            f'<p>{html.escape(str(view.get("problem") or ""))}</p>'
            "<p>文件存在但读不出来（权限、占用或磁盘故障）。这与「文件不存在」"
            "和「文件为空」是三种不同状态，本页分开报。</p></section>")


def _empty(view: dict) -> str:
    """An existing stream with no rows at all — a fact, not a fault."""
    return (f'<p class="empty">文件存在但没有任何事件：'
            f'<code>{html.escape(view.get("path") or "events.jsonl")}</code> '
            f"共 {html.escape(str(view.get('total_bytes') or 0))} 字节、"
            f"{html.escape(str(view.get('bad_lines') or 0))} 行不可解析。"
            "这不是「未找到」，也不是读取失败——引擎还没往这个文件写过东西。</p>")


def _filters(view: dict) -> str:
    """The four published families as links; the current one is marked."""
    current = str(view.get("filter") or "")
    current_attr = ' aria-current="true"'
    all_mark = "" if current else current_attr
    items = [f'<a href="{html.escape(PAGE_PATH)}"{all_mark}>全部</a>']
    for name, label, _prefix in FILTERS:
        mark = current_attr if current == name else ""
        items.append(f'<a href="{html.escape(PAGE_PATH)}?type={html.escape(name)}"'
                     f"{mark}>{html.escape(label)}</a>")
    return ('<nav aria-label="事件类型"><p class="hint">按类型过滤（预定义，'
            "不提供任意匹配）：</p>" + "".join(items) + "</nav>")


def _missing(view: dict) -> str:
    """判据 3: absent data prints as 「未找到」, never as an empty table."""
    return (f'<section class="error" role="alert" aria-labelledby="events-missing">'
            f'<h2 id="events-missing">未找到事件流</h2>'
            f'<p>{html.escape(str(view.get("problem") or ""))}</p></section>')


def _source(view: dict) -> str:
    """Which file was read and how much of it — the evidence for 判据 2."""
    segments = view.get("segments") or []
    files = "、".join(f"<code>{html.escape(name)}</code>" for name in segments)
    return (f'<p class="hint">文件：{files or "—"}；'
            f"本次从文件末尾读了 {human_bytes(view.get('read_bytes'))}"
            f"（共解析 {html.escape(str(view.get('scanned') or 0))} 条）。</p>")


def _table(rows: list[dict]) -> str:
    cells = []
    for row in rows:
        cells.append([html.escape(row.get("at_local") or row.get("at") or ""),
                      html.escape(row.get("type") or ""),
                      html.escape(row.get("detail") or NO_DETAIL)])
    caption = "最近事件（新→旧）"
    return table(["时间", "类型", "关键字段"], cells, caption=caption,
                 empty="没有事件")


def _counts(view: dict) -> str:
    """What was skipped or cut, in words rather than a silent shorter table."""
    lines = []
    if view.get("truncated"):
        lines.append(f"扫描窗口里还有 {view['truncated']} 条匹配项未显示"
                     f"（本页显示上限 {view.get('limit')} 条）。")
    if view.get("matched") and view.get("count"):
        lines.append(f"本次显示 {view['count']} 条，来自扫描窗口内的 "
                     f"{view['matched']} 条匹配项。")
    if view.get("bad_lines"):
        lines.append(f"跳过 {view['bad_lines']} 行：不是可解析的 JSON 对象。")
    if view.get("head_partial"):
        lines.append("读到文件中间，首行是半行，已丢弃。")
    if view.get("capped"):
        lines.append("只读了文件末尾字节预算内的部分：更早的事件没有扫。")
    if not lines:
        return ""
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (f'<section class="notices" aria-labelledby="events-skipped">'
            f'<h2 id="events-skipped">本次没有显示的</h2><ul>{items}</ul></section>')


__all__ = ["PAGE_PATH", "READ_ONLY_NOTE", "render_events"]
