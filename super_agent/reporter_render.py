"""The Reporter page: item rows, status card, details and the document shell.

Split out of ``reporter.py`` (#144) because the renderer and the collector are
two jobs: ``reporter.collect`` answers "what needs doing" and writes nothing,
this module answers "how it reads". The seam is real - everything below takes
its facts from the ``report`` dict and returns strings - so the collector never
imports this module and this module never touches a file.

**Every timestamp printed here goes through** :func:`timefmt.local`. Storage
stays UTC (#144): a stored string carrying ``+08:00`` cannot be compared as
text, so moving the *stored* form would make any lexical window check wrong by
eight hours. The conversion belongs at this boundary and nowhere else.
"""
from __future__ import annotations

from . import timefmt
from .reporter_details import _health_line, _render_details
from .reporter_style import STYLE
from .reporter_text import _clip, _esc

CATEGORY_USER = "user"
CATEGORY_ROLE = "role"
CATEGORY_BLOCKED = "blocked"
CATEGORIES = (CATEGORY_USER, CATEGORY_ROLE, CATEGORY_BLOCKED)

CATEGORY_TITLES = {
    CATEGORY_USER: "待你拍板",
    CATEGORY_ROLE: "待 {role} 裁决",
    CATEGORY_BLOCKED: "卡人工",
}

_EXPIRY_TEXT = {"fresh": "新鲜", "stale": "过期", "unknown": "时间未知"}
_EXPIRY_MARK = {"fresh": "OK", "stale": "OLD", "unknown": "?"}


def _expiry_label(expiry: dict) -> str:
    """Text + symbol first; colour is decoration on top, never the message."""
    state = expiry.get("state") or "unknown"
    label = _EXPIRY_TEXT.get(state, "时间未知")
    mark = _EXPIRY_MARK.get(state, "?")
    if expiry.get("age_s") is None:
        return f"{mark} {label}"
    return f"{mark} {label}（{float(expiry['age_s']) / 3600.0:.1f}h）"


def _render_item(item: dict, tz: str | None = None) -> list[str]:
    src = item["source"] + "".join(f"+{x}" for x in item.get("also_from") or [])
    expiry = item.get("expiry") or {}
    head = [f'<span class="chip">来源 {_esc(src)}</span>',
            f'<span class="locator">{_esc(item.get("locator"))}</span>']
    if item.get("cid") is not None:
        head.append(f'<span class="chip">comment {_esc(item["cid"])}</span>')
    if expiry.get("at"):
        head.append(f'<span class="stamp">{_esc(timefmt.local(expiry["at"], tz))}</span>')
    head.append(f'<span class="expiry expiry--{_esc(expiry.get("state") or "unknown")}">'
                f'{_esc(_expiry_label(expiry))}</span>')
    facts = ["<dl class=\"facts\">"]
    if item.get("quote"):
        facts.append(f"<dt>原文</dt><dd>{_esc(_clip(item['quote'], 160))}</dd>")
    else:
        facts.append("<dt>原文</dt><dd>引用不可用（"
                     f"{_esc(item.get('quote_error') or '原因未知')}）</dd>")
    if item.get("reason"):
        facts.append(f"<dt>原因</dt><dd>{_esc(_clip(item['reason'], 120))}</dd>")
    if item["source"] == "assignment":
        extra = item.get("extra") or {}
        detail = f"状态 {extra.get('status') or '-'}"
        if extra.get("delivery") is not None:
            detail += f" · 投递 {extra['delivery']}"
        if extra.get("attempt") is not None:
            detail += f" · 第 {extra['attempt']} 次"
        facts.append(f"<dt>记录</dt><dd>{_esc(detail)}</dd>")
    facts.append(f"<dt>详情</dt><dd><code>{_esc(item.get('detail') or '-')}</code></dd>")
    facts.append("</dl>")
    out = ['<li class="item">',
           '<p class="item-head">' + "".join(head) + "</p>"] + facts
    also = list(item.get("also") or [])
    if also:
        # A count nobody can read is the same loss as a dropped row. The reasons
        # differ between the merged rows, so they are listed, not summarised.
        out.append(f'<p class="muted">另 {len(also)} 条同一投递的记录：</p>')
        out.append('<ul class="merged">')
        for entry in also[:5]:
            label = entry.get("source") or "-"
            if entry.get("verb"):
                label += f"/{entry['verb']}"
            reason = _clip(entry.get("reason") or "（无原因）", 120)
            out.append(f'<li>{_esc(label)}：{_esc(reason)}</li>')
        out.append("</ul>")
        if len(also) > 5:
            out.append(f'<p class="muted">还有 {len(also) - 5} 条未列出。</p>')
    out.append("</li>")
    return out


def _render_status(report: dict, tz: str | None = None) -> list[str]:
    status = report.get("status")
    counts = report.get("counts") or {}
    label = {"none": ("none", "○", "无需行动"),
             "action": ("action", "!", "需要行动"),
             "unknown": ("unknown", "?", "未知")}[status]
    out = ['<section class="card" aria-labelledby="status-title">',
           '<h2 id="status-title">当前状态</h2>',
           f'<p class="badge badge--{label[0]}"><span aria-hidden="true">'
           f'{label[1]}</span><span>{label[2]}</span></p>']
    if status == "action":
        total = sum(v for v in counts.values() if v)
        out.append(f'<p class="muted">共有 {int(total)} 项待处理，见下列三类。</p>')
    if status == "unknown":
        out.append('<p class="muted">数据源不可读，无法据此判断有无待办；'
                   '下列条数为未知，不是 0。</p>')
    sources = report.get("sources") or {}
    out.append('<dl class="facts">')
    bits = []
    for name, probe in sources.items():
        state = "ok" if probe.get("valid") else (
            "缺失" if not probe.get("exists") else "坏")
        bits.append(f"{name}={state}")
    out.append(f'<dt>数据源</dt><dd>{_esc(" · ".join(bits))}</dd>')
    out.append('<dt>health</dt><dd>'
               f'{_esc(_health_line(report.get("engine") or {}, tz))}</dd>')
    out.append("</dl>")
    reasons = report.get("unknown_reasons") or []
    if reasons:
        out.append('<ul class="plain">')
        for reason in reasons:
            out.append(f'<li>未知原因：{_esc(reason)}</li>')
        out.append("</ul>")
    if report.get("source_error"):
        out.append(f'<p class="warn">数据源构建失败：{_esc(report["source_error"])}</p>')
    if report.get("quotes_missing"):
        out.append(f'<p class="muted">引用不可用：{int(report["quotes_missing"])} '
                   '条（每行注明原因）</p>')
    out.append("</section>")
    return out


def render(report: dict) -> str:
    """Compose the page. Pure: every fact it prints is already in ``report``.

    One HTML document, no script tag and therefore no event binding at all -
    there is nothing here that a ``Content-Security-Policy`` would have to
    allow. Status is always carried by words (``无需行动``/``未知``/``过期``);
    the colour classes only reinforce it.
    """
    status = report.get("status")
    counts = report.get("counts") or {}
    items = list(report.get("items") or [])
    role = report.get("role")
    tz = report.get("display_tz")

    out = ["<!DOCTYPE html>",
           '<html lang="zh-CN">',
           "<head>",
           '<meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
           '<meta name="color-scheme" content="light">',
           "<title>需要我做什么 · super_agent reporter</title>",
           "<style>" + STYLE + "</style>",
           "</head>",
           "<body>",
           '<div class="shell">',
           '<header class="page-header">',
           "<h1>需要我做什么</h1>",
           f'<p class="meta">role={_esc(role)} · '
           f'at={_esc(timefmt.local(report.get("at"), tz))} · '
           f'state={_esc(report.get("state_dir"))}</p>',
           "</header>",
           '<nav class="toc" aria-label="页面分区">',
           "<ul>",
           '<li><a href="#status-title">当前状态</a></li>']
    for index, category in enumerate(CATEGORIES, start=1):
        title = CATEGORY_TITLES[category].format(role=role)
        out.append(f'<li><a href="#cat-{category}">{_esc(title)}</a></li>')
    out.append("</ul>")
    out.append("</nav>")
    out.append("<main>")
    out.append('<div class="shell-stack">')
    out.extend(_render_status(report, tz))

    for index, category in enumerate(CATEGORIES, start=1):
        title = CATEGORY_TITLES[category].format(role=_esc(role))
        rows = [it for it in items if it["category"] == category]
        count = counts.get(category)
        if count is None:
            head = (f'{index}. {title}（未知；已知 {len(rows)} 项）' if rows
                    else f"{index}. {title}（未知）")
        else:
            head = f"{index}. {title}（{int(count)}）"
        out.append('<section class="card" '
                   f'aria-labelledby="cat-{category}">')
        out.append(f'<h2 id="cat-{category}">{_esc(head)}</h2>')
        if count is None:
            out.append('<p class="muted">未知（数据源不可读，见「当前状态」）</p>')
        if rows:
            out.append('<ul class="items">')
            for row in rows:
                out.extend(_render_item(row, tz))
            out.append("</ul>")
        elif count == 0:
            out.append('<p class="muted">无</p>')
        out.append("</section>")

    out.extend(_render_details(report, tz))
    out.append("</div>")
    out.append("</main>")
    out.append("<footer>")
    out.append('<p class="muted">只读视图：不派单、不催办、不改状态；'
               '无脚本，故无事件绑定。</p>')
    out.append("</footer>")
    out.append("</div>")
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"
