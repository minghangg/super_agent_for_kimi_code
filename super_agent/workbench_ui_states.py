"""Shared wording for the two failure states of the audit pages (#153).

Why this module exists
----------------------
``/events`` and ``/audit`` each answer the same three questions when a log is not
readable — is the file absent, unreadable, or empty — and the first two rounds
proved that writing those answers twice goes wrong twice:

* round 1: ``_bytes`` and ``_text`` were byte-identical in both page modules;
* round 2: ``_read_failure`` was cropped out of them and written a third time;
* round 2 P2-1: the empty-file wording was fixed on ``/audit`` only, and the
  events copy went on claiming 「还没写过」 beside a count of two unparsable lines.

So the wording lives here once, parameterised by ``noun`` (「事件流」／「台账」)
and by the numbers the view already computed. **No page renders these sentences
itself**; a third copy is a P1 by the supervisor's standing rule (cid 7292460296).

Three sentences, three states, and the rule each one keeps:

* :func:`unreadable` — the file exists and nothing could be read. It carries
  ``role="alert"`` and **no count**: a zero beside a read failure is the lie
  round 1 shipped.
* :func:`empty_note` — the file exists and holds no row. It distinguishes
  「never written」 from 「written, nothing parsable」 by the numbers, because
  claiming the first while showing ``bad_lines=2`` is self-contradictory
  (QA 7292403991 P2-1).
* :func:`skipped` — the block listing what this read did not show: unreadable
  segments, a byte budget, discarded fragments, unparsable lines.
"""
from __future__ import annotations

import html

from .workbench_ui_page import human_bytes

#: ``state -> (id, heading)``. The id is the anchor a test pins, so a page cannot
#: quietly render the wrong state under the right words.
UNREADABLE = ("unreadable", "读取失败，不显示任何计数")
MISSING = ("missing", "未找到")

#: What each state means in one clause, printed under the heading.
MEANINGS = {
    "events": {
        "unreadable": "事件流存在但读不出来（权限、占用或磁盘故障）。"
                      "这与「文件不存在」和「文件为空」是三种不同状态，本页分开报。",
        "empty": "引擎还没往这个文件写过东西。",
    },
    "audit": {
        "unreadable": "台账存在但读不出来。这与「没有这个文件」和「台账为空」是三种"
                      "不同状态，本页分开报。",
        "empty": "这个工作台还没有记录过任何写操作。",
    },
}


def missing(problem: str, *, noun: str, name: str) -> str:
    """The red block for 「文件不存在」 — heading, reason, and no count.

    Separate from :func:`unreadable` because the remedy differs: this one says
    the path resolved to nothing, that one says the file is there and refused to
    open. Both were also page-local twins differing by one constant until round
    3 (QA 7292403991's standing rule), so both live here now.
    """
    return (f'<section class="error" role="alert" aria-labelledby="{name}-missing">'
            f'<h2 id="{name}-missing">未找到{noun}</h2>'
            f'<p>{html.escape(str(problem or ""))}</p></section>')


def unreadable(problem: str, *, kind: str, name: str) -> str:
    """The red block for 「存在但读不出来」 — heading, reason, meaning, no count."""
    meaning = MEANINGS[kind]["unreadable"]
    return (f'<section class="error" role="alert" aria-labelledby="{name}-unreadable">'
            f'<h2 id="{name}-unreadable">{html.escape(UNREADABLE[1])}</h2>'
            f'<p>{html.escape(str(problem or ""))}</p>'
            f"<p>{html.escape(meaning)}</p></section>")


def empty_note(noun: str, *, size, bad_lines, kind: str) -> str:
    """「存在但一行可显示都没有」 — three cases told apart by the numbers.

    ``size`` is ``total_bytes``, ``bad_lines`` what failed to parse. A non-zero
    ``bad_lines`` proves the file **was** written to, so that case must not end
    with 「还没写过」.
    """
    try:
        total = int(size or 0)
    except (TypeError, ValueError):
        total = 0
    try:
        bad = int(bad_lines or 0)
    except (TypeError, ValueError):
        bad = 0
    if total and bad:
        text = (f"{noun} {_bytes(total)}，读到的 {bad} 行全部不是可解析的 "
                "JSON 对象：文件被写过，但本页一行也认不出来。")
    elif total:
        text = f"{noun} {_bytes(total)}，末尾没有可显示的行（剩下的都是空行）。"
    else:
        text = (f"{noun}是空文件（0 字节）：{MEANINGS[kind]['empty']}"
                "这不是「未找到」，也不是读取失败。")
    return f'<p class="empty">{html.escape(text)}</p>'


def skipped(lines: list[str]) -> str:
    """The 「本次没有显示的」 block; empty input renders nothing."""
    items = [line for line in (lines or []) if line]
    if not items:
        return ""
    body = "".join(f"<li>{html.escape(line)}</li>" for line in items)
    return ('<section class="notices" aria-labelledby="read-skipped">'
            '<h2 id="read-skipped">本次没有显示的</h2>'
            f"<ul>{body}</ul></section>")


def _bytes(size: int) -> str:
    """One implementation of the units lives in ``workbench_ui_page``."""
    return human_bytes(size)


__all__ = ["MEANINGS", "MISSING", "UNREADABLE", "empty_note", "missing",
           "skipped", "unreadable"]
