"""``/audit``: the deployment's write ledger, newest first (#153 F3).

Why this module exists
----------------------
``/events`` answers what the **engine** did. It cannot answer 「谁改过什么」: the
engine logs its own rounds, while the ledger records the writes people made —
which project, which act, what came out. 判据「F3」 of #153 names the shape
exactly: ``{t, who, task, act, out, ok, tok}``.

**Read-only, like the event page.** Nothing here appends; an audit page that could
write its own rows would be worth nothing as an audit. The writers that do change
this file keep their own modules (:mod:`workbench_ledger_io`), and this one shares
nothing with them beyond the byte-level reader.

**One file, two row shapes, one page.** The live ledger holds both:

* the shape F3 names — ``{t, who, task, act, out, ok, tok}`` — about 500 rows;
* the shape the engine writes today — ``{t, role, act, repo, issue, ok, note}``,
  which is the newer 4 900 rows.

Printing only the first shape would leave ``who``/``task``/``out`` blank on every
recent row, which reads as "this deployment records nothing" — the opposite of
what the file says. So each row is **projected** onto F3's names
(:func:`audit_row`) and keeps ``shape`` so the page can say which one it came
from. Neither spelling wins: ``who`` and ``role`` are the same fact, and a page
that preferred one would hide half the history.

**Newest first is a sort, not an assumption.** The live file's first row is
``2026-10-28`` and the file grew downward, but 判据「按时间倒序」 is about the
answer, not the file: a deployment whose clock stepped backwards has an
out-of-order file, and sorting by instant is what makes the page right anyway.
Rows whose ``t`` will not parse keep their text and sort to the end, where the
reader can see that they are unusual rather than silently dropped.

**A missing ledger says so** (判据 3). ``ledger.jsonl`` absent means this
workbench has recorded no write, which is a different statement from "this page
looked in the wrong place" — and the page must not render either as an empty
table with a zero.
"""
from __future__ import annotations

from pathlib import Path

from . import timefmt, workbench_ui_config
from . import workbench_jsonl_tail as tail_mod
from .workbench_ui_cell import flatten

#: The append-only record of write operations, relative to a runtime root.
LEDGER_NAME = "ledger.jsonl"

#: How many rows one request renders. The page is a reading aid, not an export.
LIMIT = 100

#: The fields F3 names, in the order the table prints them.
FIELDS = ("t", "who", "task", "act", "out", "ok", "tok")

#: ``shape -> (label, 一句话)``. The page prints the label; ``legacy`` is F3's own
#: spelling, ``engine`` the one the engine writes now, ``mixed`` a row carrying
#: both (some rows have ``who`` **and** ``role``), and ``bare`` a row with neither
#: — a hand-written line, which the page must not present as either shape.
SHAPES = {
    "legacy": ("旧式", "who／task／out 齐全"),
    "engine": ("引擎式", "role／repo＋issue／note，缺省字段由本页转写"),
    "mixed": ("两种都有", "本行同时带 who 与 role"),
    "bare": ("无归属", "既没有 who 也没有 role"),
}


def audit_view(insp: dict) -> dict:
    """The registry row's view: no query string, no filter (边界: no grep)."""
    return audit(insp)


def audit(insp: dict, *, limit: int = LIMIT) -> dict:
    """The newest ``limit`` write rows, time descending; never raises."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    out = {"ok": True, "warnings": [line for line in (problem,) if line],
           "root": str(root), "limit": int(limit), "path": "", "found": False,
           "count": 0, "total": 0, "rows": [], "oldest": "", "newest": "",
           "shapes": {}, "scanned": 0, "read_bytes": 0, "bad_lines": 0,
           "capped": False, "head_partial": 0, "problem": "", "code": ""}
    base, found = tail_mod.locate(root, doc, cfg, LEDGER_NAME)
    if not found:
        out["code"] = "ledger_missing"
        out["problem"] = (f"未找到 {LEDGER_NAME}（查过声明目录与 data/、state/）："
                          "这个工作台还没有记录过写操作，或路径配置不同")
        return out
    out["found"] = True
    out["path"] = workbench_ui_config.relative_to_root(base, root)
    return _fill_rows(out, found, int(limit))


def _fill_rows(out: dict, found: list, limit: int) -> dict:
    """Read the tail and fill ``out``: failure code, or rows plus their counts.

    Exactly ``limit`` rows are read: a scan that took 2 000 to print 100 would
    make ``total`` a number about the reader rather than about the ledger.
    """
    read = tail_mod.read_tail(found, limit=limit)
    for key in ("scanned", "read_bytes", "bad_lines", "capped", "head_partial",
                "total_bytes"):
        out[key] = read[key]
    reason = _read_failure(read)
    if reason:
        out["code"] = "ledger_unreadable"
        out["problem"] = reason
        out["rows"] = []
        out["count"] = out["total"] = 0
        return out
    rows = [audit_row(row) for row in read["rows"]]
    rows.sort(key=order, reverse=True)
    out["total"] = len(rows)
    out["rows"] = rows[:limit]
    out["count"] = len(out["rows"])
    out["newest"] = rows[0]["t_local"] if rows else ""
    out["oldest"] = rows[-1]["t_local"] if rows else ""
    out["shapes"] = shape_counts(rows)
    return out


def _read_failure(read: dict) -> str:
    """Why this ledger could not be read, or ``""`` when it could.

    Same rule as the events side (QA 7292045188 P0): the reader reports failed
    segments, and this turns them into a code the page can render as a red box.
    An unreadable ledger must never reach the table as zero rows.
    """
    problems = list(read.get("errors") or [])
    if not problems:
        return ""
    detail = "；".join(f"{Path(item.get('segment') or '?').name}：{item.get('reason')}"
                      for item in problems)
    return f"读不出 {LEDGER_NAME}（存在但读取失败）：{detail}"


def audit_row(row: dict) -> dict:
    """One ledger row projected onto :data:`FIELDS`, whichever shape it uses.

    ``who`` = ``who`` or ``role``; ``task`` = ``task``, else ``repo#issue``, else
    ``session``; ``out`` = ``out`` or ``note``. The projection is stated rather
    than merged blindly: a row carrying both spellings is ``mixed`` and its own
    fields win, which is why ``shape`` travels with the answer.
    """
    has_who, has_role = bool(row.get("who")), bool(row.get("role"))
    if has_who and has_role:
        shape = "mixed"
    elif has_role:
        shape = "engine"
    elif has_who:
        shape = "legacy"
    else:
        shape = "bare"
    stamp = row.get("t")
    moment = timefmt.instant(stamp)
    return {"t": str(stamp or ""), "t_local": timefmt.local(stamp),
            "t_epoch": moment.timestamp() if moment else None,
            "who": flatten(row.get("who") or row.get("role")),
            "task": flatten(row.get("task")) or target_of(row),
            "act": flatten(row.get("act")),
            "out": flatten(row.get("out") or row.get("note")),
            "ok": row.get("ok") if isinstance(row.get("ok"), bool) else None,
            "tok": _int(row.get("tok")), "shape": shape,
            "raw": str(row.get("t") or "")}


def target_of(row: dict) -> str:
    """``repo#issue``, else the session id, else ``""`` — the row's subject."""
    repo = flatten(row.get("repo"))
    issue = row.get("issue")
    if repo and issue not in (None, ""):
        return f"{repo}#{issue}"
    if repo:
        return repo
    return flatten(row.get("session"))


def shape_counts(rows: list[dict]) -> dict:
    """How many of each row shape this scan saw; the page prints it."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["shape"]] = counts.get(row["shape"], 0) + 1
    return counts


def order(row: dict) -> tuple:
    """Newest first; an unparsable ``t`` sorts last, then by task name for ties."""
    epoch = row.get("t_epoch")
    return (epoch is not None, epoch or 0.0, row.get("task") or "")


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = ["FIELDS", "LEDGER_NAME", "LIMIT", "SHAPES", "audit", "audit_row",
           "audit_view", "order", "shape_counts", "target_of"]
