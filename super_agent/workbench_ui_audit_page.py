"""Markup for ``/audit`` (#153 F3).

Why a module of its own
-----------------------
:mod:`super_agent.workbench_ui_audit` decides what the ledger holds; this decides
what a person reads. The two failure modes this page owns are not the event page's:
an **absent** ledger is a deployment that recorded nothing (a fact about the
workbench), while a ledger whose newest rows are unparsable is a fact about the
file — and a reader has to be able to tell them apart from the page alone.

Two rules decide the markup.

**Three prose columns get their own rows, not cells.** ``act`` and ``out`` are
sentences a person wrote; squeezing them into a table cell makes the widest column
the least readable one. The table carries when／who／task／outcome, and each act is
expanded underneath it as a definition list in the order the ledger recorded.

**No filter, no form.** 边界 of #153 says no arbitrary matching, and this page has
nothing to filter on that a closed set would help with — a ledger is read
newest-first or searched by cid, and the latter already lives on ``/search``.
"""
from __future__ import annotations

import html

from .workbench_ui_audit import FIELDS, SHAPES
from .workbench_ui_page import human_bytes, kv, page, table, warnings
from .workbench_ui_projects_page import UNKNOWN, refusal

#: The sentence F3's read-only requirement turns into. 判据「只读」 is about
#: behaviour, so the page states it where a reader lands rather than in a footer.
READ_ONLY_NOTE = ("只读视图：本页只读 ledger.jsonl，GET 不追加、不改写、不清理任何一行。"
                  "台账由引擎与写操作工具自己维护。")


def render_audit(view: dict) -> str:
    """F3: the newest write operations, time descending."""
    title = "操作审计"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="audit")
    body = [warnings(view.get("warnings") or [])]
    body.append(f'<p class="hint">{html.escape(READ_ONLY_NOTE)}</p>')
    if not view.get("found"):
        body.append(_missing(view))
        return page(title, "".join(body), here="audit")
    if view.get("code") == "ledger_unreadable":
        body.append(_unreadable(view))
        return page(title, "".join(body), here="audit")
    body.append(_source(view))
    rows = view.get("rows") or []
    if not rows:
        body.append(_empty(view))
        return page(title, "".join(body), here="audit")
    body.append(_table(rows))
    body.append(_details(rows))
    body.append(_counts(view))
    return page(title, "".join(body), here="audit")


def _unreadable(view: dict) -> str:
    """An existing ledger that cannot be read — never rendered as zero rows."""
    return (f'<section class="error" role="alert" aria-labelledby="ledger-unreadable">'
            f'<h2 id="ledger-unreadable">读取失败，不显示任何计数</h2>'
            f'<p>{html.escape(str(view.get("problem") or ""))}</p>'
            "<p>台账存在但读不出来。这与「没有这个文件」和「台账为空」是三种"
            "不同状态，本页分开报。</p></section>")


def _empty(view: dict) -> str:
    """Zero rows: an empty file and an all-unparsable one are different facts.

    The first version printed 「台账存在，但末尾没有可解析的记录行」 for both
    (QA 7292045188 P2-2). An empty file has no line to fail on, so saying its
    lines did not parse describes something that never happened.
    """
    size = view.get("total_bytes") or 0
    bad = view.get("bad_lines") or 0
    if size and bad:
        text = (f"台账 {human_bytes(size)}，读到的 {bad} 行全部不是可解析的 "
                "JSON 对象：文件被写过，但本页一行也认不出来。")
    elif size:
        text = (f"台账 {human_bytes(size)}，末尾没有可显示的行"
                "（剩下的都是空行）。")
    else:
        text = ("台账是空文件（0 字节）：这个工作台还没有记录过任何写操作。"
                "这不是「未找到」，也不是读取失败。")
    return f'<p class="empty">{html.escape(text)}</p>'


def _missing(view: dict) -> str:
    """判据 3: an absent ledger says 「未找到」 and shows no zero."""
    return (f'<section class="error" role="alert" aria-labelledby="ledger-missing">'
            f'<h2 id="ledger-missing">未找到台账</h2>'
            f'<p>{html.escape(str(view.get("problem") or ""))}</p>'
            "<p>「没有这个文件」与「台账里没有记录」是两件事：前者可能是路径不对，"
            "后者说明这个工作台还没人写过。</p></section>")


def _source(view: dict) -> str:
    span = ""
    if view.get("newest") and view.get("oldest"):
        span = (f"；本次读到的范围 {html.escape(view['oldest'])} → "
                f"{html.escape(view['newest'])}")
    shapes = view.get("shapes") or {}
    kinds = "，".join(f"{html.escape(SHAPES[name][0])} {count} 条"
                     for name, count in sorted(shapes.items()) if name in SHAPES)
    return (f'<p class="hint">台账：<code>{html.escape(view.get("path") or UNKNOWN)}'
            f"</code>；本次从文件末尾读了 {human_bytes(view.get('read_bytes'))}"
            f"（解析 {html.escape(str(view.get('scanned') or 0))} 行）{span}。</p>"
            f'<p class="hint">行形状：{kinds or "无"}。'
            "旧式行用 who／task／out，引擎式行用 role／repo＋issue／note；"
            "本页把它们投影到同一组列，两种都算「记过」。见 "
            '<a href="/api/audit.json">/api/audit.json</a> 的 shape 字段。</p>')


def _table(rows: list[dict]) -> str:
    cells = []
    for index, row in enumerate(rows):
        cells.append([html.escape(row.get("t_local") or row.get("t") or UNKNOWN),
                      html.escape(row.get("who") or UNKNOWN),
                      html.escape(row.get("task") or UNKNOWN),
                      _outcome(row),
                      html.escape(str(row.get("tok")) if row.get("tok") is not None
                                  else UNKNOWN),
                      f'<a href="#act-{index}">看动作</a>'])
    return table(["时间", "who", "task", "结果", "tok", "动作"],
                 cells, caption="写操作（新→旧）", empty="台账里没有记录")


def _outcome(row: dict) -> str:
    """``ok`` as a word plus its colour, because ``True`` reads as noise.

    ``None`` is a row that carried no ``ok`` at all, which is not the same as a
    failure: the ledger's own writers always set it, so an absent one is a
    hand-written row, and the page says so instead of guessing.
    """
    value = row.get("ok")
    if value is True:
        return '<span class="state--ok">成功</span>'
    if value is False:
        return '<span class="state--bad">失败</span>'
    return f'<span class="none">{UNKNOWN}</span>'


def _details(rows: list[dict]) -> str:
    """Every act and outcome in full, one block per row, in table order."""
    blocks = []
    for index, row in enumerate(rows):
        pairs = [(FIELDS[2], row.get("task") or UNKNOWN),
                 (FIELDS[3], row.get("act") or UNKNOWN),
                 (FIELDS[4], row.get("out") or UNKNOWN),
                 ("时间", row.get("t") or UNKNOWN)]
        blocks.append(f'<section class="block" id="act-{index}" '
                      f'aria-labelledby="act-{index}-h">'
                      f'<h2 id="act-{index}-h">'
                      f'{html.escape(row.get("who") or UNKNOWN)}：'
                      f'{html.escape(row.get("task") or UNKNOWN)}</h2>'
                      f'{kv([(name, str(value)) for name, value in pairs])}'
                      "</section>")
    return "".join(blocks)


def _counts(view: dict) -> str:
    lines = []
    if view.get("bad_lines"):
        lines.append(f"跳过 {view['bad_lines']} 行：不是可解析的 JSON 对象。")
    if view.get("head_partial"):
        lines.append("读到文件中间，首行是半行，已丢弃。")
    if view.get("capped"):
        lines.append("只读了文件末尾字节预算内的部分：更早的记录没有扫。")
    if not lines:
        return ""
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (f'<section class="notices" aria-labelledby="audit-skipped">'
            f'<h2 id="audit-skipped">本次没有显示的</h2><ul>{items}</ul></section>')


__all__ = ["READ_ONLY_NOTE", "render_audit"]
