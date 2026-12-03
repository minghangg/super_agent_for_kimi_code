"""Recent activity for the overview page: two windows over a bounded read (#177).

Why this module exists
----------------------
The overview's second section answers 「近 24 小时／近 7 天发生了什么」 from
``events.jsonl`` and ``index.json``. Both halves of that answer have a failure
mode that looks like a number, so they are worth their own module with their own
reasons written down:

* **A window is only as wide as the read.** ``events.jsonl`` on the live
  deployment is 26 277 rows over three segments (4.6 MB). :func:`read_tail`
  bounds the read, so a seven-day count is a seven-day count only when the read
  got that far — the answer therefore carries ``oldest_at`` and ``complete``,
  and the page prints the reach instead of presenting a sample as a total.
* **An arbitration has no event of its own.** ``Engine._maybe_arbitrate_review``
  writes a ``qa_arbitration:<assignment>:<cid>`` key into ``index.json``'s
  ``pm_frames`` table and a ``route.decided`` row that **a blocked verdict also
  writes**. Counting ``route.decided`` would count ordinary blocked verdicts as
  arbitrations; counting every ``exception=True`` frame would count them twice.
  The prefix is the only fact that distinguishes the two.

The four families are the ticket's own words — 收口／退回／仲裁／换血 — and each
maps to a record type its writer actually logs. Reading them from one place is
what keeps the two windows from disagreeing about what a close is.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from . import timefmt, workbench_ui_config
from . import workbench_jsonl_tail as tail_mod

#: The file the section reads, through its rotations.
EVENTS_NAME = "events.jsonl"

#: How much of the stream one request may touch. Measured on the live deployment
#: (26 277 rows, 4.6 MB): 12 MiB reads the whole family in ~130 ms and reaches
#: back five days, while the reader's 1 MiB default reached back four hours and
#: would have made 「近 7 天」 a label over a ten-hour sample.
MAX_BYTES = 12 << 20

#: Rows kept before filtering. Sized above the live stream so a seven-day window
#: is honest today; on a larger deployment ``complete`` goes false and the page
#: prints the reach, which is the only claim a bounded read can make.
SCAN_ROWS = 40000

#: The two windows the ticket names, in the order the page prints them.
WINDOWS = (("24h", "近 24 小时", 24), ("7d", "近 7 天", 24 * 7))

#: Event types per family, each the type its writer logs. ``closed`` takes three
#: because a thread can end by QA pass, by a reconcile pass, or by an assignment
#: completing on its own; ``rejected`` is handled apart because it shares its
#: event type with the passing reviews.
EVENT_FAMILIES = (
    ("closed", "收口", ("thread.completed", "assignment.completed",
                        "close_reconcile.passed")),
    ("rotated", "换血", ("session.rotated",)),
)

#: The ``pm_frames`` key prefix an arbitration writes (#169).
ARBITRATION_PREFIX = "qa_arbitration:"

#: Sample rows kept **per family** per window. Per family rather than a flat
#: newest-N: the log is dominated by closes (34 of one day's 60 rows), so a
#: newest-12 sample showed one family and left 「退回 18」 with nothing behind it.
SAMPLE_PER_FAMILY = 3


def activity(root: Path, doc: dict, cfg, now: datetime,
             index_doc: dict) -> dict:
    """Both windows over one bounded read; never raises, never writes."""
    base, found = tail_mod.locate(root, doc, cfg, EVENTS_NAME)
    out = {"ok": True, "path": "", "found": bool(found), "problem": "",
           "oldest_at": "", "complete": False, "scanned": 0, "bad_lines": 0,
           "windows": [], "notes": [],
           "arbitrations": arbitrations(index_doc)}
    if not found:
        out["ok"] = False
        out["problem"] = (f"未找到 {EVENTS_NAME}（含 .1／.2 轮转件）："
                          "引擎还没写过，或路径配置不同")
        return out
    read = tail_mod.read_tail(found, limit=SCAN_ROWS, max_bytes=MAX_BYTES)
    if tail_mod.take(read, out, name=EVENTS_NAME, code="events_unreadable"):
        return out
    out["path"] = workbench_ui_config.relative_to_root(base, root)
    rows = read["rows"]
    out["oldest_at"] = str((rows[-1] if rows else {}).get("at") or "")
    out["complete"] = len(rows) < SCAN_ROWS and not read.get("capped")
    for key, title, hours in WINDOWS:
        window = _window(key, title, hours, rows, now)
        # The arbitration count comes from the frames, merged here rather than in
        # the page: two windows each deciding which source to read is how they
        # start disagreeing about one number.
        window["counts"]["arbitrations"] = _count(
            out["arbitrations"], now, hours)
        # An arbitration has no event row, so it would otherwise be the one
        # number on the page with nothing behind it (QA 7376131271 P2). Its
        # samples come from the frames that own the fact, merged into the same
        # list so the table keeps one shape.
        window["samples"].extend(
            arbitration_samples(out["arbitrations"], now, hours))
        window["total"] = sum(count for count in window["counts"].values()
                              if count is not None)
        out["windows"].append(window)
    if not out["complete"]:
        out["notes"].append(
            f"只读到最近 {len(rows)} 条事件（上限 {SCAN_ROWS} 条／"
            f"{MAX_BYTES >> 20} MiB）；覆盖到 {out['oldest_at'] or '未知'}，"
            "更早的不在里面。")
    return out


def _window(key: str, title: str, hours: int, rows: list[dict],
            now: datetime) -> dict:
    """One window's counts and per-family samples over rows already in memory."""
    cutoff = now - timedelta(hours=hours)
    counts = {name: 0 for name, _label, _types in EVENT_FAMILIES}
    counts["rejected"] = 0
    counts["arbitrations"] = None
    kept = {name: 0 for name in counts}
    samples = []
    for row in rows:
        moment = timefmt.instant(row.get("at"))
        if moment is None or moment < cutoff:
            continue
        family = family_of(row)
        if family is None:
            continue
        counts[family] += 1
        if kept[family] < SAMPLE_PER_FAMILY:
            kept[family] += 1
            samples.append(sample(row, family, moment))
    return {"key": key, "title": title, "hours": hours,
            "since": cutoff.isoformat(), "since_local": timefmt.local(cutoff),
            "counts": counts,
            "total": sum(count for count in counts.values()
                         if count is not None),
            "samples": samples}


def family_of(row: dict) -> str | None:
    """Which family this event belongs to, or ``None`` for the rest of the log.

    A QA return is an ``assignment.qa_review`` whose ``verdict`` is ``reject``;
    the ``pass`` rows of the same type are not returns and are left out, which is
    why the pair cannot simply be part of :data:`EVENT_FAMILIES`.
    """
    kind = str(row.get("type") or "")
    if kind == "assignment.qa_review":
        return "rejected" if str(row.get("verdict") or "") == "reject" else None
    for name, _label, types in EVENT_FAMILIES:
        if kind in types:
            return name
    return None


def sample(row: dict, family: str, moment: datetime) -> dict:
    """One row of the activity table, with the shared event summary reused.

    The summary drops the ``thread=`` pair because the table prints the thread as
    its own (linked) column; keeping it would print the same key twice in one
    row, which is the shape that makes a table unreadable.
    """
    from . import workbench_ui_events as events_mod

    return {"at": str(row.get("at") or ""),
            "at_local": timefmt.local(row.get("at")),
            "family": family,
            "type": str(row.get("type") or ""),
            "thread": str(row.get("thread") or ""),
            "detail": _without_thread(events_mod.detail(row)),
            "epoch": moment.timestamp()}


def _without_thread(detail: str) -> str:
    """Drop the ``thread=…`` pair from an ``event.detail`` string."""
    pairs = [part for part in str(detail or "").split("，")
             if part and not part.startswith("thread=")]
    return "，".join(pairs)


def arbitrations(index_doc: dict) -> dict:
    """``{ok, path, problem, rows}`` from the frames that own the fact.

    ``index_doc`` is :func:`super_agent.workbench_index.document`'s answer, so
    the caller opens ``index.json`` once for this section and the project cards.
    """
    from . import workbench_index as index_mod

    path = str(index_doc.get("path") or "")
    if not index_doc.get("ok"):
        return {"ok": False, "path": path,
                "problem": index_doc.get("problem") or "index.json 读不出",
                "rows": []}
    table, problem = index_mod.table(index_doc["raw"], "pm_frames")
    if table is None:
        return {"ok": False, "path": path,
                "problem": problem or "index.json 没有 pm_frames 表", "rows": []}
    rows = []
    for key, rec in sorted(table.items()):
        if not str(key).startswith(ARBITRATION_PREFIX) or not isinstance(rec, dict):
            continue
        moment = timefmt.instant(rec.get("at"))
        if moment is None:
            continue
        rows.append({"at": str(rec.get("at") or ""),
                     "at_local": timefmt.local(rec.get("at")),
                     "thread": str(rec.get("thread") or ""),
                     "issue": rec.get("issue"),
                     "epoch": moment.timestamp()})
    rows.sort(key=lambda item: -item["epoch"])
    return {"ok": True, "path": path, "problem": "", "rows": rows}


def _count(found: dict, now: datetime, hours: int) -> int | None:
    """How many arbitrations fall in one window; ``None`` when unreadable."""
    if not found.get("ok"):
        return None
    cutoff = (now - timedelta(hours=hours)).timestamp()
    return sum(1 for row in found["rows"] if row["epoch"] >= cutoff)


def arbitration_samples(found: dict, now: datetime, hours: int) -> list[dict]:
    """The window's newest arbitrations as sample rows, at most one family's worth.

    An arbitration is a frame in ``index.json``, not a line in ``events.jsonl``,
    so :func:`sample` cannot build its detail from an event. The detail names the
    frame's own facts instead, and the family key is ``arbitrations`` — the same
    key the count uses, which is what makes a row findable from its number.
    """
    if not found.get("ok"):
        return []
    cutoff = (now - timedelta(hours=hours)).timestamp()
    out = []
    for row in found["rows"]:
        if row["epoch"] < cutoff:
            continue
        if len(out) >= SAMPLE_PER_FAMILY:
            break
        out.append({"at": row["at"], "at_local": row["at_local"],
                    "family": "arbitrations", "type": ARBITRATION_PREFIX.rstrip(":"),
                    "thread": row.get("thread") or "",
                    "detail": f"issue={row.get('issue')}",
                    "epoch": row["epoch"]})
    return out


__all__ = ["ARBITRATION_PREFIX", "EVENTS_NAME", "EVENT_FAMILIES", "MAX_BYTES",
           "SAMPLE_PER_FAMILY", "SCAN_ROWS", "WINDOWS", "activity",
           "arbitration_samples", "arbitrations", "family_of", "sample"]
