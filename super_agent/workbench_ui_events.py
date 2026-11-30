"""``/events``: the engine's own event stream, as a read-only view (#153 F2).

Why this module exists
----------------------
``/health`` says whether the engine is alive. It does not say **what it did each
round**, and that is the first question an operator asks when a delivery did not
arrive. ``events.jsonl`` already answers it — ``Store.log_event`` appends one row
per thing that happened — but nothing read it back, so diagnosing one refusal
meant opening a 2.4 MB file in an editor.

**This view triggers nothing.** It is a reader over a file the engine writes; no
row it produces is consumed by the engine, and nothing here writes, rotates or
truncates. The page repeats that sentence where a reader lands (照 #153 正文引
codebuddy2api ``admin_api.py:1269`` 的注释纪律).

**Filtering is a closed set of prefixes, not a grep.** 边界 of #153 refuses
arbitrary search: a regex box over an event log is an unbounded cost on a request
and a second query language beside the one the search page already owns. The four
prefixes the issue names are published in :data:`FILTERS`; anything else is
refused **with the reason and the legal set**, because a page that silently
dropped an unknown filter would answer "no events of that type" for a typo.

**A missing file is 「未找到」, not an empty list** (判据 3): the two answers point
at different faults — a deployment that has not run yet, versus a path this page
resolved wrongly — so the view carries ``found`` separately from ``count``.
"""
from __future__ import annotations

from pathlib import Path

from . import timefmt, workbench_ui_config
from . import workbench_jsonl_tail as tail_mod
from .workbench_ui_cell import flatten

#: The file, relative to a runtime root. Rotations (``.1``, ``.2``) come with it.
EVENTS_NAME = "events.jsonl"

#: 判据「按类型过滤」's four families, in nav order. ``value`` is the prefix the
#: event's ``type`` must start with; the trailing dot is what keeps ``route`` from
#: also matching a future ``routed.x``.
FILTERS = (
    ("route", "路由（route.*）", "route."),
    ("assignment", "作业（assignment.*）", "assignment."),
    ("session", "会话（session.*）", "session."),
    ("launcher", "启动器（launcher.*）", "launcher."),
)

#: How many rows one request renders. The dispatch's 正例 says 100.
LIMIT = 100

#: What the page prints per row when the event carries none of the fields this
#: table shows. Not an error: most event types are small.
NO_DETAIL = "（本条无摘要字段）"

#: The fields a row's detail is built from, in reading order. A whitelist rather
#: than "everything else": the full row is in the JSON endpoint, and an unfiltered
#: dump of 20 keys per line is unreadable in a table cell.
DETAIL_FIELDS = ("thread", "issue", "assignment", "key", "sid", "comment_id",
                 "requirement_id", "revision", "verdict", "reason", "state",
                 "mode", "round_seq", "level", "status", "detail")


def events_view(insp: dict, query: str = "") -> dict:
    """The registry row's view: ``?type=`` picks one published family."""
    from . import workbench_ui_query as query_mod

    return events(insp, query_mod.value(query, "type"))


def events(insp: dict, wanted: str = "", *, limit: int = LIMIT) -> dict:
    """The newest ``limit`` events, optionally only one family; never raises."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    out = {"ok": True, "warnings": [line for line in (problem,) if line],
           "root": str(root), "limit": int(limit), "filter": "", "filter_label": "",
           "filters": [{"name": name, "label": label}
                       for name, label, _prefix in FILTERS],
           "path": "", "segments": [], "found": False, "count": 0, "matched": 0,
           "rows": [], "truncated": 0, "scanned": 0, "read_bytes": 0,
           "bad_lines": 0, "capped": False, "head_partial": 0, "problem": "",
           "code": ""}
    prefix, code, message = _filter(wanted)
    out["filter"], out["code"], out["problem"] = wanted, code, message
    if code:
        return out
    base, found = tail_mod.locate(root, doc, cfg, EVENTS_NAME)
    if not found:
        out["code"] = "events_missing"
        out["problem"] = (f"未找到 {EVENTS_NAME}（含 .1／.2 轮转件；查过声明目录与 "
                          "data/、state/）：引擎还没写过，或路径配置不同")
        return out
    out["found"] = True
    out["path"] = workbench_ui_config.relative_to_root(base, root)
    out["segments"] = [workbench_ui_config.relative_to_root(seg, root)
                       for seg in found]
    return _fill_rows(out, found, prefix, int(limit))


def _fill_rows(out: dict, found: list, prefix: str, limit: int) -> dict:
    """Read the tail and fill ``out``: failure code, or rows plus their counts."""
    read = tail_mod.read_tail(found, limit=tail_mod.MAX_SCAN_ROWS)
    for key in ("scanned", "read_bytes", "bad_lines", "capped", "head_partial",
                "total_bytes"):
        out[key] = read[key]
    reason = _read_failure(read)
    if reason:
        out["code"] = "events_unreadable"
        out["problem"] = reason
        out["rows"] = []
        out["count"] = out["matched"] = 0
        return out
    rows = [row for row in read["rows"] if _matches(row, prefix)]
    # ``matched`` is what the scan window held; ``count`` is what this page
    # renders. Printing the window size as the count would make the JSON say
    # 2 000 beside a 100-row table.
    out["matched"] = len(rows)
    out["rows"] = [event_row(row) for row in rows[:limit]]
    out["count"] = len(out["rows"])
    out["truncated"] = max(0, len(rows) - limit)
    return out


def _read_failure(read: dict) -> str:
    """Why this stream could not be read, or ``""`` when it could.

    A failure is a **value the caller must see** (QA 7292045188 P0): the first
    version let an unreadable file arrive as an empty one, so 「读不出来」 and
    「一条都没有」 rendered the same. The reason names each segment, because one
    unreadable rotation beside a readable live file is a different fault from a
    stream nothing can open.
    """
    problems = list(read.get("errors") or [])
    if not problems:
        return ""
    detail = "；".join(f"{Path(item.get('segment') or '?').name}：{item.get('reason')}"
                      for item in problems)
    return f"读不出 {EVENTS_NAME}（存在但读取失败）：{detail}"


def _filter(wanted: str) -> tuple[str, str, str]:
    """``(prefix, code, problem)`` for the ``?type=`` value.

    Empty means "no filter". A published name maps to its prefix; an unknown value
    is refused by name so the page can print the legal set rather than silently
    answering zero rows.
    """
    text = str(wanted or "").strip()
    if not text:
        return "", "", ""
    for name, _label, prefix in FILTERS:
        if text == name:
            return prefix, "", ""
    return "", "filter_unknown", (
        f"{text!r} 不是本页支持的过滤项：只认 "
        + "、".join(name for name, _label, _prefix in FILTERS)
        + "。本页不提供任意匹配（#153 边界）")


def _matches(row: dict, prefix: str) -> bool:
    return not prefix or str(row.get("type") or "").startswith(prefix)


def event_row(row: dict) -> dict:
    """One event as the page shows it: an instant, its type, and its key fields.

    ``at`` is kept raw as well as formatted so the JSON endpoint and the table
    cannot disagree, and an unparsable stamp keeps its text instead of becoming a
    blank the reader would read as "no time recorded".
    """
    stamp = row.get("at")
    moment = timefmt.instant(stamp)
    return {"at": str(stamp or ""), "at_local": timefmt.local(stamp),
            "at_epoch": moment.timestamp() if moment else None,
            "type": str(row.get("type") or ""), "detail": detail(row)}


def detail(row: dict) -> str:
    """The row's key fields as ``k=v`` pairs, in :data:`DETAIL_FIELDS` order."""
    parts = []
    for name in DETAIL_FIELDS:
        value = row.get(name)
        if value is None or value == "" or isinstance(value, bool) and not value:
            continue
        parts.append(f"{name}={flatten(value)}")
    return "，".join(parts) or NO_DETAIL


__all__ = ["DETAIL_FIELDS", "EVENTS_NAME", "FILTERS", "LIMIT", "NO_DETAIL",
           "detail", "event_row", "events", "events_view"]
