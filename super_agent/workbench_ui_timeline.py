"""One issue's timeline and the backlog, from the engine's own ledger (#152 A4/A5).

Why this module exists
----------------------
The page answers "what is this deployment" and "which project is where". Neither
answers 「这张单怎么走到现在的」 or 「哪张单卡最久没人动」, and both questions are
answered by data the engine already writes: ``index.json``'s ``routes``,
``pm_frames``, ``release_frames``, ``close_reconcile`` and the delivery comment
id on each assignment.

Four rules decide the shape of everything below, and each is a hard criterion
from the dispatch rather than a preference.

* **Time is compared as an instant, never as text.** ``timefmt.instant`` parses
  ``+00:00`` and ``+08:00`` rows; ``"+08:00"`` sorts *after* ``"+00:00"`` as a
  string while being eight hours earlier, so a lexical sort would put yesterday
  after today (硬判据 2).
* **An absent table is not an empty one.** Each source reports
  ``{ok, count, problem}``; a source whose table is missing says why, and a source
  with no record *for this issue* says 「无记录」 rather than ``0`` (硬判据 4).
* **A stall is decided by the last activity, not by when work began.** The
  newest ``updated_at``, route, frame or reconcile check wins; ``created_at`` is
  carried only so the page can show the contrast. A ten-day-old issue with a
  comment yesterday is **not** stalled (硬判据 3).
* **Nothing here writes and nothing here fetches.** Every fact comes from files
  under the runtime root; the cid link is built from the thread key, not from an
  API call.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import issuekey, timefmt, workbench_ui_config
from . import workbench_index as index_mod
from . import workbench_ui_backlog as backlog_mod

#: Sources A4 names, in the order their rows arrive when times tie. ``label`` is
#: what the page prints; ``table`` is the ``index.json`` key it reads.
SOURCES = (
    ("routes", "路由决策"),
    ("pm_frames", "PM 投帧"),
    ("release_frames", "发布帧"),
    ("close_reconcile", "关单对账"),
    ("assignments", "交付"),
)

#: How many events one timeline prints. The page is a reading aid, not an export:
#: 208 routes over 97 issues is fine, but one thread can carry dozens.
EVENT_LIMIT = 200

#: How many matches one search prints.
SEARCH_LIMIT = 50

#: The backlog half lives in :mod:`super_agent.workbench_ui_backlog` and is
#: re-exported so a caller reads one import per subject; the constant and the
#: functions are the same objects, not copies.
IDLE_STALL_S = backlog_mod.IDLE_STALL_S
backlog = backlog_mod.backlog


def load(insp: dict) -> dict:
    """Root, document, allowlist and the index document — read once."""
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    return {"root": root, "cfg": cfg, "doc": doc, "doc_problem": problem,
            "listed": workbench_ui_config.projects(root, doc, cfg),
            "index": index_mod.document(root, doc, cfg)}


# ------------------------------------------------------------------ A4 timeline
def target(text) -> dict:
    """Normalise what the operator typed into ``{issue, thread, problem}``.

    Accepted: ``81``, ``#81``, ``owner/repo#81``. Anything else is refused with
    a sentence rather than searched for: a page that silently searched for the
    literal text would answer "no records" for a typo, which reads as 「这张单没
    有记录」 — a different and wrong fact.
    """
    raw = str(text or "").strip()
    if not raw:
        return {"issue": None, "thread": "", "problem": ""}
    repo, number = issuekey.split_key(raw.lstrip("#"))
    if number is None:
        return {"issue": None, "thread": "",
                "problem": f"{raw!r} 既不是单号也不是 owner/repo#N"}
    return {"issue": number, "thread": issuekey.thread_key(repo, number) if repo else "",
            "problem": ""}


def timeline_view(insp: dict, query: str = "") -> dict:
    """The registry row's view: A4 for ``?issue=``, nothing when it is absent."""
    from . import workbench_ui_query as query_mod

    return timeline(insp, query_mod.value(query, "issue"))


def timeline(insp: dict, text, *, now: datetime | None = None) -> dict:
    """A4: one issue's events, oldest first, plus which sources could be read."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ctx = load(insp)
    wanted = target(text)
    out = {"ok": True, "warnings": list(insp.get("warnings") or []),
           "root": str(ctx["root"]), "query": str(text or ""),
           "issue": wanted["issue"], "problem": wanted["problem"],
           "threads": [], "thread": "", "events": [], "sources": [],
           "truncated": 0, "issue_url": ""}
    if not raw_ok(ctx):
        out["ok"] = False
        out["code"] = ctx["index"]["code"]
        out["errors"] = [ctx["index"]["problem"]]
        return out
    raw = ctx["index"]["raw"]
    if wanted["problem"]:
        return out
    if wanted["issue"] is None:
        return out
    threads = threads_for(raw, wanted["issue"], wanted["thread"])
    out["threads"] = threads
    if not threads:
        out["code"] = "issue_unknown"
        out["problem"] = f"#{wanted['issue']} 在本地台账里没有任何记录"
        return out
    if wanted["thread"] and wanted["thread"] in threads:
        # The operator named the repository, so there is nothing to disambiguate.
        thread = wanted["thread"]
    elif len(threads) > 1:
        out["code"] = "issue_ambiguous"
        out["problem"] = (f"#{wanted['issue']} 在多个仓库都出现过，请写 "
                          "owner/repo#N 指明是哪一个")
        return out
    else:
        thread = threads[0]
    out["thread"] = thread
    out["issue_url"] = issue_url(thread)
    events, sources = collect(raw, thread, now=now)
    out["events"] = events[:EVENT_LIMIT]
    out["truncated"] = max(0, len(events) - EVENT_LIMIT)
    out["sources"] = sources
    return out


def raw_ok(ctx: dict) -> bool:
    return bool(ctx["index"]["ok"])


def threads_for(raw: dict, number: int, pinned: str) -> list[str]:
    """Every thread key the ledger holds for ``number``, sorted; ``pinned`` first.

    A bare number is ambiguous the moment two repositories use it — which the
    live ledger does — so the answer is "say which repository", not a guess.
    """
    found: set[str] = set()
    for name, _label in SOURCES:
        table, _problem = index_mod.table(raw, name)
        for rec in index_mod.records(table or {}):
            thread = str(rec.get("thread") or "")
            repo, num = issuekey.split_key(thread)
            if num == number and repo:
                found.add(thread)
    if pinned:
        # ``close_reconcile`` is keyed by thread with no ``thread`` field inside,
        # so the pinned key is also a candidate in its own right.
        found.add(pinned)
    return sorted(found)


def collect(raw: dict, thread: str, *, now: datetime | None = None
            ) -> tuple[list[dict], list[dict]]:
    """``(events, sources)`` for one thread. Each source is judged separately."""
    events: list[dict] = []
    sources: list[dict] = []
    for name, label in SOURCES:
        table, problem = index_mod.table(raw, name)
        if table is None:
            sources.append({"name": name, "label": label, "ok": False, "count": 0,
                            "problem": problem})
            continue
        rows = (delivery_events(table) if name == "assignments"
                else frame_events(name, table, thread))
        rows = [row for row in rows if row["thread"] == thread]
        for row in rows:
            # Built from the thread key, not fetched: the page never calls the
            # API (边界), so a cid is a link only when its thread names a repo.
            row["url"] = comment_url(thread, row["cid"])
        sources.append({"name": name, "label": label, "ok": True,
                        "count": len(rows), "problem": ""})
        events.extend(rows)
    events.sort(key=_order)
    return events, sources


def frame_events(name: str, table: dict, thread: str) -> list[dict]:
    """Rows of one table, as events; the record's own fields become the detail."""
    out = []
    for key, rec in sorted(table.items()):
        if not isinstance(rec, dict):
            continue
        if name == "close_reconcile":
            out.extend(_reconcile_events(key, rec))
            continue
        row_thread = str(rec.get("thread") or "")
        if not row_thread:
            continue
        kind, text = _kind_of(name, rec)
        out.append(event(rec.get("at"), name, kind, row_thread,
                         cid=rec.get("comment_id"), text=text, key=str(key)))
    return out


def _kind_of(name: str, rec: dict) -> tuple[str, str]:
    """``(kind, reading)`` — what this record did, in the page's vocabulary.

    A4 asks for 「结果（ok／refused／verdict）」 on every row, so each branch reads
    the outcome fields its table actually has. ``pm_frames`` carries
    ``refused``/``ok``/``undeliverable`` and **not** ``verdict``: reading only
    ``exception`` here drew 66 of the live table's 174 refused frames as ordinary
    deliveries (QA 7289855004 P1-1).
    """
    if name == "routes":
        verdict = str(rec.get("verdict") or "")
        reading = f"verdict={verdict or '?'}" if verdict else "无 verdict"
        reading += _outcome(rec)
        if rec.get("permanent"):
            reading += "，已标永久"
        return "route", reading
    if name == "pm_frames":
        kind = str(rec.get("kind") or "pm_verdict")
        reading = "例外帧" if rec.get("exception") else "结论帧"
        if rec.get("undeliverable"):
            reading += "，投不出"
        return kind, reading + _outcome(rec)
    if str(rec.get("source") or "") == "at" or str(rec.get("kind") or "") == "at_question":
        return "at_question", "AT 问卷帧" + _outcome(rec, on_write=True)
    return "release", "QA 结论" + _outcome(rec, on_write=True)


def _outcome(rec: dict, *, on_write: bool = False) -> str:
    """``，被拒`` / ``，未送出`` / ``，已投递`` from the outcome fields.

    One implementation for the four tables, because the wording is the answer to
    「这一帧送到了吗」 and four spellings would let a reader compare apples to
    oranges between rows.

    ``on_write`` is for the two tables that record **only** a frame that landed
    (``release_frames``/``at_frames`` are written after the dispatch succeeds —
    see ``Engine._mark_release``): they carry no ``ok`` field at all, and reading
    that absence as 「结果未记录」 would throw away the one fact their existence
    already states. Any other record that carries none of the three fields says
    so rather than borrowing a neighbour's verdict.
    """
    if rec.get("refused"):
        return "，被拒"
    if rec.get("ok") is True:
        return "，已投递"
    if rec.get("ok") is False:
        return "，未送出"
    return "，已投递（帧只在投递成功后写入）" if on_write else "，结果未记录"


def _reconcile_events(thread: str, rec: dict) -> list[dict]:
    """``close_reconcile`` holds two instants per thread: first and last check."""
    out = []
    first = rec.get("first_checked_at")
    if first:
        out.append(event(first, "close_reconcile", "reconcile_start", thread,
                         cid=None, text="开始关单对账", key=thread))
    checked = rec.get("checked_at")
    if checked:
        status = str(rec.get("status") or "?")
        attempts = rec.get("attempts")
        problems = [name for name, ok in (rec.get("conditions") or {}).items()
                    if ok is False]
        text = f"对账 {status}"
        if attempts:
            text += f"，第 {attempts} 次"
        if problems:
            text += "，未满足：" + "、".join(problems)
        out.append(event(checked, "close_reconcile", "reconcile", thread,
                         cid=None, text=text, key=thread))
    return out


def delivery_events(table: dict) -> list[dict]:
    """One event per delivered comment id, stamped by the assignment's last change.

    The ledger stores **no** per-comment time: ``delivery_comment_id`` says which
    comment was the delivery, and the nearest instant it keeps is
    ``updated_at``. Saying so is the honest answer — a page that printed the
    comment's own time would have to fetch it from GitHub, which this page does
    not do (边界：不接 GitHub API).
    """
    out = []
    for rec in index_mod.records(table):
        thread = str(rec.get("thread") or "")
        if not thread:
            continue
        cids = list(rec.get("delivery_cids") or []) or \
            ([rec["delivery_comment_id"]] if rec.get("delivery_comment_id") else [])
        for cid in cids:
            out.append(event(rec.get("updated_at"), "assignments", "delivery",
                             thread, cid=cid,
                             text=(f"{rec.get('role') or '?'} 交付"
                                   "（时刻取自 assignment.updated_at，"
                                   "台账不单独存交付时刻）"),
                             key=str(rec.get("id") or "")))
    return out


def event(at, source: str, kind: str, thread: str, *, cid, text: str,
          key: str = "") -> dict:
    """One row of the stream; ``at`` is kept raw so an unparsable one shows."""
    moment = timefmt.instant(at)
    return {"at": str(at or ""), "at_local": timefmt.local(at),
            "at_epoch": moment.timestamp() if moment else None,
            "source": source, "kind": kind, "thread": thread,
            "cid": int(cid) if _is_int(cid) else None,
            "text": text, "key": key}


def _is_int(value) -> bool:
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


def _order(row: dict) -> tuple:
    """Chronological; an unparsable or missing instant sorts to the end."""
    epoch = row.get("at_epoch")
    return (epoch is None, epoch or 0.0, SOURCES_LABELS.get(row["source"], ""),
            str(row.get("cid") or ""))


SOURCES_LABELS = {name: label for name, label in SOURCES}


def issue_url(thread: str) -> str:
    """``owner/repo#N`` -> the GitHub issue page, or ``""`` without both halves."""
    repo, number = issuekey.split_key(thread)
    if not repo or number is None:
        return ""
    return f"https://github.com/{repo}/issues/{number}"


def comment_url(thread: str, cid) -> str:
    """``owner/repo#N`` + cid -> the comment's permalink, or ``""``."""
    base = issue_url(thread)
    if not base or cid is None:
        return ""
    return f"{base}#issuecomment-{int(cid)}"

__all__ = ["EVENT_LIMIT", "IDLE_STALL_S", "SEARCH_LIMIT", "SOURCES",
           "SOURCES_LABELS", "backlog", "collect", "comment_url",
           "delivery_events", "event", "frame_events", "issue_url", "load",
           "target", "threads_for", "timeline", "timeline_view"]
