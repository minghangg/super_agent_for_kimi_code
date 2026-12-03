"""Value formatting for the overview page: text vs markup, never both (#177).

Why a module of its own
-----------------------
Two of this page's primitives disagree about escaping, and mixing them is what
QA 7376131271 found twice in one delivery:

* ``kv`` **escapes** both sides itself, so it will render ``<span class="none">—</span>``
  as visible tags and ``a&b`` as ``a&amp;b``;
* ``table`` takes **markup** cells, so it needs the dimmed ``—`` as a span.

So there are two forms of every value here, and the rule is one sentence:

**A value fed to a primitive is raw; a value spliced into markup by hand is
escaped where it is spliced.**

``_num_text`` / ``_text`` are the ``kv`` forms. ``_num`` / ``_duration`` are the
``table`` forms. Two pages importing this are the reason it is a module rather
than four helpers at the bottom of ``workbench_ui_overview_page`` — that file
crossed the 300 logic-line target, and formatting is a subject of its own.
"""
from __future__ import annotations

from .workbench_ui_shell import UNKNOWN

#: The dimmed mark, for a ``table`` cell. One constant: two spellings of it is
#: how one cell starts printing the bare dash and its neighbour a grey one.
MARKUP_UNKNOWN = f'<span class="none">{UNKNOWN}</span>'


def duration(seconds) -> str:
    """A quiet time as a short phrase (**markup**); ``None`` prints 「—」.

    Never 「0 秒」 for an unknown: the in-flight table's whole point is that "just
    started" and "when did this start" are different cells.

    Local rather than shared with ``workbench_ui_health_page._age``: that one
    stops at 「小时」 and this one needs days, because an assignment can sit for a
    week. Folding them would change what an existing page prints.
    """
    if not is_number(seconds):
        return MARKUP_UNKNOWN
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return MARKUP_UNKNOWN
    if value < 90:
        return f"{value:.0f} 秒"
    if value < 5400:
        return f"{value / 60:.0f} 分"
    if value < 172800:
        return f"{value / 3600:.1f} 小时"
    return f"{value / 86400:.1f} 天"


def num(value) -> str:
    """A count as **markup**, or a dimmed 「—」. ``0`` stays ``"0"``.

    For ``table`` cells only. For ``kv`` use :func:`num_text`.
    """
    return num_text(value) if is_number(value) else MARKUP_UNKNOWN


def num_text(value) -> str:
    """A count as **raw text**, or the bare ``UNKNOWN`` mark.

    The ``kv`` form: ``kv`` escapes, so this returns ``—`` rather than a span
    (QA 7376131271 P1-1 — a state file with no ``stats.breaker_dropped`` printed
    the span literally).
    """
    return str(int(value)) if is_number(value) else UNKNOWN


def is_number(value) -> bool:
    """Whether ``value`` is a count. ``True`` is refused: it is a flag, not one."""
    return not (value is None or value == "" or isinstance(value, bool))


def text(value) -> str:
    """A field as **raw text**, ``UNKNOWN`` when absent — never ``None``.

    Raw because every caller feeds it to :func:`kv`; escaping here would be the
    second escape (P1-2, measured as ``a&amp;amp;b``).
    """
    if value is None or value == "" or isinstance(value, bool):
        return UNKNOWN
    return str(value)


__all__ = ["MARKUP_UNKNOWN", "duration", "is_number", "num", "num_text", "text"]
