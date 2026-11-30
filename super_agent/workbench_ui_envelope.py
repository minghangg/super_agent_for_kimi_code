"""The front page's envelope-gap block (#165 §3 第三步 / 判据 6e).

The delivery strip grew past the 300 logic-line target the moment this block
landed, so it lives here instead of inside ``workbench_ui_home_page``. Three
questions, three functions - a row for the key/value table, a warning line, and
whether the block turns red - because the page calls each of them once and
splitting further would be three one-line modules.

The rule that shapes every branch: **「读不出」和「没有缺口」必须长得不一样.**
A missing counter prints UNKNOWN with its reason, never 0 (#163 established the
same rule for ``breaker_dropped``; this is the second fact of that shape).
"""
from __future__ import annotations

import html


def label() -> str:
    """The row's name in the delivery table."""
    return "envelope 缺口 N 条（今日）"


def value(view: dict) -> str:
    """The counter as text: a number, or UNKNOWN when the file cannot say one."""
    today = view.get("envelope_mismatch_today")
    return "UNKNOWN" if today is None else str(int(today))


def note(view: dict) -> str:
    """The warning paragraph, or ``""`` when there is nothing to warn about.

    Two different sentences on purpose: "the counter could not be read" is a
    deployment problem, and "the counter is above zero" is a routing problem.
    Folding them into one line is how a reader learns to skip both.
    """
    problem = str(view.get("envelope_mismatch_problem") or "")
    if problem:
        return ('<p class="notices" role="alert">envelope 缺口数不可知：'
                + html.escape(problem)
                + "。缺这个数不等于没有缺口。</p>")
    if view.get("envelope_mismatch_red"):
        return ('<p class="notices" role="alert">今天有 '
                f'{int(view.get("envelope_mismatch_today") or 0)} 条 envelope '
                "本该识别却没识别（见 envelope_unknown.log）："
                "这些消息没有走到唤醒链，需要人看一眼。</p>")
    return ""


__all__ = ["label", "note", "value"]


def newest_text(newest: dict) -> str:
    """``at #issue evidence`` for the last notice; the blank parts dropped.

    The formatter lives beside the strip rather than in the page: ``_newest``
    and this row were two spellings of the same three fields.
    """
    return " ".join(part for part in (
        str(newest.get("at") or ""),
        f'#{newest["issue"]}' if newest.get("issue") is not None else "",
        str(newest.get("evidence") or "")) if part)


__all__ = ["label", "newest_text", "note", "value"]
