"""The page shell and the markup primitives every workbench page shares (#175).

Why this module exists
----------------------
``workbench_ui_page`` was three things at once: the document shell (one ``<html>``
per page, plus the head, the skip link, the skip target and the footer), the four
primitives every page composes from, and five page renderers. It crossed the 300
logic-line target because of the third part, and the first two are what a W2-W7
page needs to reuse — so they live here and ``workbench_ui_page`` re-exports every
name, which is why no page module changed.

**The shell is the one layout decision this order makes** (#175 criterion 3). Every
page gets the same four regions in the same order: a head with the eyebrow, the
page title, the project/logged-in line and the global nav; then ``<main>``; then a
footer that says what the page will not do. A later page adds a nav row and a
sentence — it does not add a header.

**One head is not a template with slots.** The old form filled five ``cur_*``
placeholders positionally and raised ``KeyError`` at render time when one was
missing (#159 事实 1); :func:`_nav` compares ``name == here`` instead, and the
checkpoint that keeps a hand-written nav from coming back lives in
``tests/test_workbench_ui_registry.py``.

Every value is escaped with :func:`html.escape` at the point it is inserted, so a
repository name or a warning string containing ``<`` cannot become a tag. A
primitive that takes markup (``table``'s cells) says so in its docstring and its
callers pass values that are already escaped or built from these primitives.
"""
from __future__ import annotations

import html

from . import workbench_ui_registry as registry
from .workbench_ui_style import STYLE

_SHELL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title} · safkc 工作台</title>
<style>{style}</style>
</head>
<body>
<a href="#content" class="skip-link">跳到主要内容</a>
<header class="bar">
<p class="eyebrow">safkc 工作台</p>
<h1>{title}</h1>
{meta}
{nav}
</header>
<main id="content" tabindex="-1">
{body}
</main>
<footer><p class="hint">本地页：读取零写入；写配置走表单 preview → confirm → apply（CSRF 隐藏字段＋签名 plan_token＋维护锁），不启停进程、不提供任意文件读取。</p></footer>
</body>
</html>
"""


def _nav(here: str) -> str:
    """Nav bar from the registry; ``aria-current`` on the row named ``here``.

    The old form was one hand-written anchor per page whose placeholder was
    filled by a five-argument ``str.format`` call, so a page missing from that
    argument list raised ``KeyError`` at render time (#159 事实 1).
    """
    current = ' aria-current="page"'
    items = [f'<a href="{html.escape(path)}"{current if name == here else ""}>'
             f"{html.escape(title)}</a>" for path, title, name in registry.nav()]
    return '<nav aria-label="页面">\n' + "\n".join(items) + "\n</nav>"


def _meta(project: str = "", *, logged_in: bool = True) -> str:
    """The head line under the title: the project, the login state, the scope.

    Three slots because W2-W7 fill them and a page that grew its own header would
    be a second layout (criterion 3). Only the project is optional: login state is
    always known here, because this shell is rendered by whoever already decided
    whether the request was authorised — the token form is the one caller that
    says ``logged_in=False``, and it says it explicitly rather than by omission.
    """
    parts = [f'<span class="muted">{"已登录" if logged_in else "未登录"}</span>']
    if project:
        parts.append(f'<span class="muted">项目：{html.escape(project)}</span>')
    return '<p class="head-meta">' + " · ".join(parts) + "</p>"


def page(title: str, body: str, *, here: str = "", project: str = "",
         logged_in: bool = True) -> str:
    """Assemble one document; ``here`` marks the current nav item."""
    return _SHELL.format(title=html.escape(title), style=STYLE,
                         nav=_nav(here), meta=_meta(project, logged_in=logged_in),
                         body=body)


def table(headers: list[str], rows: list[list[str]], *, caption: str,
          empty: str) -> str:
    """One data table. ``caption`` is its accessible name, never a visual title.

    The caption is required rather than optional because ``<table>`` without one
    has no accessible name at all, and a page of four tables gives a screen
    reader four "table" announcements it cannot tell apart.

    ``rows`` carry **markup**, not text: a cell may hold a link or a span built by
    one of these primitives. The callers escape their own values, which is why
    this function does not escape the cells.
    """
    if not rows:
        return (f'<table><caption>{html.escape(caption)}</caption></table>'
                f'<p class="empty">{html.escape(empty)}</p>')
    head = "".join(f'<th scope="col">{html.escape(name)}</th>' for name in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{cell}</td>" for cell in row)
        body.append(f"<tr>{cells}</tr>")
    return (f'<table><caption>{html.escape(caption)}</caption>'
            f'<thead><tr>{head}</tr></thead><tbody>'
            + "".join(body) + "</tbody></table>")


def kv(rows: list[tuple[str, str]]) -> str:
    """A key/value list as one card. Escapes both sides."""
    items = "".join(
        f"<dt>{html.escape(name)}</dt><dd>{html.escape(str(value))}</dd>"
        for name, value in rows)
    return f'<dl class="kv">{items}</dl>'


def warnings(lines: list[str], *, level: str = "WARN") -> str:
    """A yellow block, or ``""``. An empty list renders nothing at all."""
    if not lines:
        return ""
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (f'<section class="notices" aria-labelledby="warn-{level}">'
            f'<h2 id="warn-{level}">{html.escape(level)}</h2>'
            f"<ul>{items}</ul></section>")


def query_form(name: str, label: str, value, button: str) -> str:
    """A GET form that carries one question in the query string.

    GET because the page writes nothing and the token lives in the cookie
    (#151): a POST form could not send the CSRF header a write route requires,
    and this control has no write behind it at all. Shared by the timeline and
    the search page rather than written twice — the second copy is where the
    ``autocomplete="off"`` would go missing.
    """
    return ('<form method="get" action="" class="token">'
            f'<label for="{html.escape(name)}">{html.escape(label)}</label>'
            f'<input id="{html.escape(name)}" name="{html.escape(name)}" type="text" '
            f'autocomplete="off" value="{html.escape(str(value or ""))}">'
            f'<button type="submit">{html.escape(button)}</button></form>')


def yes_no(value, yes: str = "是", no: str = "否") -> str:
    return html.escape(yes if value else no)


#: What a cell shows when a value could not be computed. Never ``0``, and never a
#: guess: three page modules spelled this constant before #175, and the failure it
#: guards (an unknown count printing as zero) is one answer, not three.
UNKNOWN = "—"


def refusal(page_title: str, lines: list[str], *, hint: str = "",
            heading: str = "读取失败，不显示计数", tail: str = "") -> str:
    """The red box: a read that failed, with its reason and **no numbers**.

    One implementation (#175): four modules built this section by hand, and the
    difference between them was wording, not shape - a ``role="alert"``, one
    ``<h2>`` naming the block, the reasons as a list, then optionally a sentence
    that says what to do. ``heading``, ``hint`` and ``tail`` are parameters
    because the pages genuinely say different things: 「不显示计数」 on a page whose
    numbers are all suspect, 「不显示任何数字」 on the health page, and the home
    page's extra sentence explaining that a fix needs no restart. Folding those
    into one sentence would drop which of the three a reader is looking at.

    ``page_title`` is accepted and unused: every call site already has the page's
    name in hand and passes it first, and a signature that refused it would make
    four modules edit their call sites for no reader's benefit. It is named in
    full rather than ``_title`` so a caller reading the signature is not misled
    into thinking the box will print it.
    """
    items = "".join(f"<li>{html.escape(line)}</li>" for line in (lines or ["读取失败"]))
    note = f"<p>{html.escape(hint)}</p>" if hint else ""
    return (f'<section class="error" role="alert" aria-labelledby="read-error">'
            f'<h2 id="read-error">{html.escape(heading)}</h2>'
            f"<ul>{items}</ul>{note}{tail}</section>")


def human_bytes(value) -> str:
    """A byte count as ``1.2 MB`` / ``12.3 KB`` / ``60 字节``, or ``—`` when unknown.

    One implementation for every page that reports how much it read
    (``/events`` and ``/audit`` both print it, and the second copy is where the
    units would drift — QA 7292045188 P1-2). ``None`` and a non-number print
    ``—``: an unreadable size must not look like zero bytes.
    """
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    if size >= 1 << 20:
        return f"{size / (1 << 20):.1f} MB"
    if size >= 1 << 10:
        return f"{size / (1 << 10):.1f} KB"
    return f"{size:.0f} 字节"


__all__ = ["STYLE", "UNKNOWN", "human_bytes", "kv", "page", "query_form",
           "refusal", "table", "warnings", "yes_no"]
