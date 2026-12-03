"""The newest event of one thread, in the project page's own vocabulary (#178).

Why a module of its own
-----------------------
The ticket asks for 「每单最近一条事件（收口／退回／仲裁／告警）一行」 on a
project's page. Picking that one row is a small piece of judgement with four
sources behind it, and it is not the timeline: #152 answers 「这张单的全部历史」
for one issue, this answers 「每张单最后发生了什么」 for every issue at once.

Two rules decide the shape:

* **The witness set is the backlog's.** ``assignments``, ``routes``, the frames,
  the verdicts and ``close_reconcile`` — the same list
  :func:`super_agent.workbench_ui_backlog.witnesses_of` publishes, so 「多久没动」
  and 「最近发生了什么」 cannot disagree about which row counts as activity.
* **A witness with no time is not an event.** An empty ``at`` is dropped, not
  sorted to either end: a row stamped 「—」 would read as 「刚刚」 or 「从没发生过」
  depending on the sort, and both are guesses.
"""
from __future__ import annotations

from . import timefmt

#: Witness table -> the word the page prints for it. The four the ticket names
#: (收口／退回／仲裁／告警) are in here; the rest are the plain-activity witnesses
#: the backlog also reads, named so a reader can tell 「裁决」 from 「交付」.
KINDS = {"routes": "退回／路由", "pm_frames": "PM 投帧", "release_frames": "发布帧",
         "supervisor_routes": "主管路由", "at_frames": "AT 帧",
         "pm_verdicts": "裁决", "at_verdicts": "AT 裁决",
         "close_reconcile": "收口", "assignments": "交付"}

SOURCE_TEXT = {"routes": "路由做出决定", "pm_frames": "PM 向下一跳投帧",
               "release_frames": "QA 结论送达", "supervisor_routes": "主管路由",
               "at_frames": "AT 问卷帧", "pm_verdicts": "PM 裁决",
               "at_verdicts": "AT 裁决", "close_reconcile": "关单对账",
               "assignments": "assignment 更新"}


def newest(thread: str, rec: dict, witnesses: dict) -> dict:
    """The thread's newest event as ``{kind, text, at, at_local, cid}``.

    ``rec`` is the ledger's ``issues`` record (it holds ``last_event_ts`` and
    ``needs_person``); ``witnesses`` is
    :func:`super_agent.workbench_ui_backlog.witnesses_of`'s answer. An empty
    result means "no witness carries a time", which the page prints as 「—」.
    """
    rows = []
    for item in candidates(thread, rec, witnesses):
        moment = timefmt.instant(item["at"])
        if moment is not None:
            rows.append((moment, item))
    if not rows:
        return {"kind": "", "text": "", "at": "", "at_local": "", "cid": None}
    _moment, best = max(rows, key=lambda pair: pair[0])
    return {"kind": best["kind"], "text": best["text"],
            "at": str(best["at"]), "at_local": timefmt.local(best["at"]),
            "cid": best.get("cid")}


def candidates(thread: str, rec: dict, witnesses: dict) -> list[dict]:
    """Every witness of this thread as ``{at, kind, text, cid}``, unranked.

    ``needs_person`` is read here and not in the backlog's witness list: it is
    「某人在等」, which is an **alert** the ticket names explicitly, while the
    backlog deliberately excludes it (a resolved entry says the opposite of
    activity).
    """
    out = []
    for item in witnesses.get(thread) or []:
        source = str(item.get("source") or "")
        out.append({"at": str(item.get("at") or ""),
                    "kind": KINDS.get(source, "活动"),
                    "text": SOURCE_TEXT.get(source, ""), "cid": None})
    if rec.get("last_event_ts"):
        out.append({"at": str(rec["last_event_ts"]), "kind": "处理",
                    "text": "引擎处理过这张单的评论", "cid": None})
    for entry in rec.get("needs_person") or []:
        if isinstance(entry, dict):
            out.append({"at": str(entry.get("at") or ""), "kind": "告警",
                        "text": str(entry.get("reason") or ""),
                        "cid": entry.get("comment_id") or None})
    return out


__all__ = ["KINDS", "SOURCE_TEXT", "candidates", "newest"]
