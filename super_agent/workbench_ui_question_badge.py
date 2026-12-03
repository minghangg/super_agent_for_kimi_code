"""The questionnaire badge and its section, rendered for two pages (#181).

Why a module
------------
Three fragments answer the same question in three places: the overview's project
table gets a 「问卷待答」 cell, its footer gets a total, and the project page gets
a section listing the questions. Written per page they would drift the moment one
of them changed its empty state — and the empty states here are the whole point
(``0`` is a real zero, ``—`` is "could not count", 「还没有问卷」 is neither).

All three read :mod:`super_agent.workbench_ui_questions`' answers and none of
them writes. They live here rather than in either page module because both use
them, and because ``workbench_ui_overview_page`` was at its 300-line target
before #181.
"""
from __future__ import annotations

import html

from .workbench_ui_page import table, warnings
from .workbench_ui_questions import STATE_WORDS
from .workbench_ui_shell import UNKNOWN


def cell(row: dict) -> str:
    """One project's pending questions, as a count chip.

    ``None`` is 「—」: the row did not carry the half, which is not zero. A real
    zero prints ``0`` **as a chip**, like every other value in this column — a
    bare ``<td>0</td>`` is what a page prints for a number it did not compute,
    and ``tests/test_workbench_ui_overview.py`` refuses that shape outright.
    """
    pending = row.get("questions_pending")
    if pending is None:
        return f'<span class="none">{UNKNOWN}</span>'
    label = f'<span class="chip">{int(pending)}</span>'
    if not pending:
        return label
    href = "/questions?state=pending"
    return f'<a href="{html.escape(href)}">{label}</a>'


def note(found: dict) -> str:
    """What the badge counts deployment-wide, and the one case it cannot."""
    if found.get("unreadable"):
        return warnings([(f"{found['unreadable']} 份问卷文件读不出，"
                          "「问卷待答」不含它们——去 atserve/questions/ 看具体文件。")],
                        level="问卷")
    total = found.get("total")
    if not total:
        return '<p class="hint">问卷：这个部署还没有任何 AT 问卷。</p>'
    return (f'<p class="hint">问卷：共 <span class="chip">{int(total)}</span> 份，'
            f'待答 <span class="chip">{int(found.get("pending") or 0)}</span> 份；'
            '<a href="/questions">去答问卷</a>。</p>')


def section(found) -> str:
    """One project's questions: a heading, the pending count, then the table.

    Absent (``None``) renders nothing: a renderer handed the assignment view
    alone was never asked about questions, and an empty box would say otherwise.
    """
    if not isinstance(found, dict):
        return ""
    head = "<h2>AT 问卷</h2>"
    if found.get("unreadable"):
        return head + warnings(
            [(f"{found['unreadable']} 份问卷文件读不出，下表不含它们。")],
            level="问卷")
    rows = found.get("rows") or []
    if not rows:
        return head + '<p class="empty">这个项目还没有 AT 问卷。</p>'
    cells = [[link(row), _revision(row), _state(row), html.escape(row["question"])
              or UNKNOWN, html.escape(row["submitted_at"]) or UNKNOWN]
             for row in rows]
    pending = int(found.get("pending") or 0)
    return (head
            + f'<p class="hint">待答 <span class="chip">{pending}</span> 份；'
              '<a href="/questions?state=pending">去答问卷</a>。</p>'
            + table(["单", "revision", "状态", "问题", "提交时刻"], cells,
                    caption="本项目的问卷", empty="无记录"))


def link(row: dict) -> str:
    """The issue number, linked to the question's own page."""
    label = (f"#{int(row['issue'])}" if row.get("issue") is not None
             else html.escape(row["thread"]))
    return f'<a href="{html.escape("/questions/" + row["id"])}">{label}</a>'


def _revision(row: dict) -> str:
    return html.escape(f"r{row['revision']}") if row.get("revision") else UNKNOWN


def _state(row: dict) -> str:
    word = STATE_WORDS.get(row.get("state"), row.get("state") or "")
    return html.escape(str(word))


__all__ = ["cell", "link", "note", "section"]
