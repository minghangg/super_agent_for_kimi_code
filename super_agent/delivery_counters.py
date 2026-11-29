"""The delivery watch's numbers, parsed once and the same way by both readers (#163).

Two readers need the same facts and used to answer them with two pieces of code:
the reporter's ``collect()`` and the front page's delivery strip. The facts are
"how many notices did the breaker drop today" and "which rows of the undelivered
log are retries, which are drop records". A second implementation of either is
how the page and the report start disagreeing about the same deployment.

Three shapes that each have a wrong answer:

* **absent is not zero.** A missing state file means the watch never ran; a
  missing ``breaker_dropped`` key means the file predates this counter. Both are
  ``None`` -- 「没有这个数」 -- never ``0``, because a page that prints 0 for an
  unread state file is the defect #163 exists to fix, moved one file over.
* **the log mixes two kinds of row.** Rows without ``reason`` are retries the
  reader will send; rows with ``reason="breaker"`` are records of drops it must
  skip. Counting them together makes the page's 未投递队列 line wrong.
* **a row that cannot be parsed counts as neither.** It is a damaged record,
  and guessing which kind it was is worse than saying nothing.

Paths are **passed in**: ``decide_watch`` writes to its own configured paths and
the page resolves them across declared runtime dirs, so a module that assumed
``root / name`` would read a different file than the one being written.
"""
from __future__ import annotations

import json
from pathlib import Path

STATE_NAME = "delivery_watch_state.json"
LOG_NAME = "delivery_undelivered.log"
REASON = "breaker"


def count(value):
    """An int, or ``None`` when the value cannot say a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_state(path) -> tuple[dict, str]:
    """``(state, problem)`` from one state file. ``problem`` non-empty ⇒ unknown."""
    path = Path(path)
    if not path.is_file():
        return {}, f"{path.name} 不存在：投递监视器未启动，或还没建立基线"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{path.name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(raw, dict):
        return {}, f"{path.name} 顶层不是对象"
    return raw, ""


def stats_of(state: dict) -> dict:
    return state.get("stats") if isinstance(state.get("stats"), dict) else {}


def breaker_dropped(state: dict):
    """Today's breaker-drop count from a parsed state, or ``None`` if unknown."""
    return count(stats_of(state).get("breaker_dropped"))


def dropped_in_file(path):
    """``(value, problem)`` for one state file: ``None`` is 「读不出」，不是 0."""
    state, problem = read_state(path)
    if problem:
        return None, problem
    if "breaker_dropped" not in stats_of(state):
        return None, "state 里没有 breaker_dropped 字段（该文件早于 #163）"
    return breaker_dropped(state), ""


def report_entry(path) -> dict:
    """The ``{"value", "problem"}`` shape ``collect()`` publishes."""
    value, problem = dropped_in_file(path)
    return {"value": value, "problem": problem}


def split_log(path) -> dict:
    """``{lines, last, breaker_lines, breaker_last, problem}`` in one pass.

    ``lines``/``last`` describe the retry queue only (rows the reader will send);
    ``breaker_lines``/``breaker_last`` describe the drop records. ``exists`` is
    the caller's business: a missing file returns zeros, and the caller reports
    「无记录」 instead of 「0 条」.
    """
    out = {"lines": 0, "last": "", "breaker_lines": 0, "breaker_last": ""}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                text = raw.strip()
                if not text:
                    continue
                if is_breaker_row_text(text):
                    out["breaker_lines"] += 1
                    out["breaker_last"] = text
                else:
                    out["lines"] += 1
                    out["last"] = text
    except OSError as exc:
        out["problem"] = f"读不出：{type(exc).__name__}: {exc}"
    return out


def is_breaker_row_text(text: str) -> bool:
    """A raw log line, judged by its ``reason``: unparsable is *not* a drop."""
    try:
        item = json.loads(text)
    except ValueError:
        return False
    return isinstance(item, dict) and item.get("reason") == REASON


__all__ = ["LOG_NAME", "REASON", "STATE_NAME", "breaker_dropped", "count",
           "dropped_in_file", "is_breaker_row_text", "read_state", "report_entry",
           "split_log", "stats_of"]
