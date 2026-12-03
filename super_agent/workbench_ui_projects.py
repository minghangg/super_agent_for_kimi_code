"""Per-project view of the read-only page (#148, #93 scout A1–A3).

Why this module exists
----------------------
Milestone 3 answers "what is this deployment" — the root, the configuration,
the backup lists. None of those answers "where has each project got to", and
that is the question a person opens the page to ask. This module adds it from
two files that already exist: the allowlist's project table and the engine's
own ``index.json`` assignment ledger.

Four rules decide the shape of everything below.

* **An unreadable ledger is not an empty one.** ``index.json`` missing, torn or
  shaped differently returns ``ok=False`` with the reason, and the page prints
  that in red. A project row then shows no count at all rather than ``0``: "the
  engine says nothing in flight" and "nobody can read what the engine said" are
  different facts, and a page that renders both as ``0`` is lying about one.
* **A project with no assignments says so.** Zero records is a fact
  (``no_records=True``) and the page writes 「无记录」; a blank cell would read as
  "fine".
* **Membership is the thread, not the issue number.** An assignment's
  ``thread`` is ``owner/repo#N``; the repository half is what says which project
  it belongs to. A record whose thread names no listed repository is counted as
  *unattributed* rather than dropped — a silent drop is how a project's counts
  stop adding up to the ledger's total.
* **A refused allowlist is not an empty project list.** The configuration half
  (:func:`workbench_ui_config.projects`) answers ``ok=False`` with a reason; it
  is passed through so the page can say why there is no table.

Counts are **assignments**, not issues: one issue may hold a worker and a QA
assignment at once, and the engine's own ``active_assignments`` counts them the
same way (:func:`super_agent.assignments.active_assignments`). The page labels
the column accordingly.

``max_active_writers`` is deliberately **not** published. ``allowlist.validate``
normalises a project to eight fields and drops that key, so nothing in the
engine enforces it; a page that re-read the raw file for it would show a limit
that has no effect, which is worse than showing none.

Nothing here writes. The allowlist is read through
:func:`workbench_ui_config.projects`, which uses the loader's pure merge and
gate instead of ``allowlist.load`` (whose reload rewrites ``.last-good``).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import assignments, issuekey, timefmt, workbench_ui_config
from . import workbench_index as index_mod
from .engine_parts import closeout as closeout_mod

#: The assignment ledger's file name, inside the runtime root.
INDEX_NAME = index_mod.INDEX_NAME

#: Non-terminal = the engine's own active set (:data:`assignments.ACTIVE_STATES`),
#: reused rather than re-listed: a second whitelist here would drift from the
#: state machine the moment a state is added.
NON_TERMINAL = assignments.ACTIVE_STATES
TERMINAL = assignments.TERMINAL_STATES

#: The four buckets A3 asks for, in the order it asks for them. Every other
#: non-terminal state is counted in ``other`` and named in the page, so a
#: ``blocked`` assignment cannot vanish from a total.
STAGES = (("working", "working"), ("waiting_review", "等 QA"),
          ("waiting_requirement", "等需求"), ("close_reconcile", "待关单"))

_NAMED = {state for state, _label in STAGES}

#: The fields a row publishes. Anything else in a record is engine bookkeeping.
ROW_FIELDS = ("id", "thread", "issue", "role", "status", "session_key",
              "updated_at", "archived_at")


def ledger_path(root, doc: dict, cfg) -> Path | None:
    """The first existing ``index.json`` among the runtime roots, else ``None``.

    Kept as a local name; where the file may live is
    :func:`super_agent.workbench_index.path`, one implementation for every
    reader of the same file (#152).
    """
    return index_mod.path(root, doc, cfg)


def ledger(root, doc: dict, cfg) -> dict:
    """``{ok, code, path, problem, records}``; never raises.

    ``path`` is root-relative, like every other path this page publishes. The
    file half is :func:`super_agent.workbench_index.document`; this function
    only projects one table of it onto the seven fields the table shows.
    """
    doc_ = index_mod.document(root, doc, cfg)
    if not doc_["ok"]:
        return {"ok": doc_["ok"], "code": doc_["code"], "path": doc_["path"],
                "problem": doc_["problem"], "records": []}
    table, _problem = index_mod.table(doc_["raw"], "assignments")
    if table is None:
        # A missing key is not "no assignments": it is a document this page does
        # not understand, and reading it as empty would report every project as
        # idle.
        return {"ok": False, "code": "index_shape", "path": doc_["path"],
                "problem": f"{doc_['path']} 没有 assignments 表（或不是对象）",
                "records": []}
    records = []
    for aid, rec in sorted(table.items()):
        if not isinstance(rec, dict):
            continue
        row = {key: rec.get(key) for key in ROW_FIELDS}
        row["id"] = str(row.get("id") or aid)
        for key in ("thread", "role", "status", "session_key", "updated_at",
                    "archived_at"):
            row[key] = str(row.get(key) or "")
        records.append(row)
    return {"ok": True, "code": "", "path": doc_["path"], "problem": "",
            "records": records}


def context(insp: dict) -> dict:
    """The four things both views need: root, document, allowlist, ledger.

    One read per request: ``projects`` and ``detail`` both start here, so a
    detail page does not parse the allowlist twice.
    """
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    return {"root": root, "cfg": cfg, "doc": doc, "doc_problem": problem,
            "listed": workbench_ui_config.projects(root, doc, cfg),
            "book": ledger(root, doc, cfg)}


def projects(insp: dict) -> dict:
    """One row per configured project: in flight, stages, last activity."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    return summary(context(insp), insp)


def detail(insp: dict, name: str) -> dict:
    """One project's assignment rows, non-terminal first; unknown name refused."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ctx = context(insp)
    data = summary(ctx, insp)
    row = next((item for item in data["projects"] if item["name"] == name), None)
    if row is None:
        known = "、".join(item["name"] for item in data["projects"]) or "（无）"
        return {"ok": False, "code": "project_unknown",
                "errors": [f"allowlist 里没有项目 {name!r}；现有：{known}"],
                "warnings": []}
    return detail_rows(ctx, data, row)


def detail_rows(ctx: dict, data: dict, row: dict) -> dict:
    """The #148 buckets for one project, from a context and a summary already read.

    Shared with :func:`super_agent.workbench_ui_project_extra.page_view`, which
    needs the same rows beside its own grouping: a page that read the ledger
    once and the assignment rows twice would answer two questions from two
    moments of a file the engine rewrites every round.
    """
    book = ctx["book"]
    repo = issuekey.repo_full(row["repo"])
    rows = [rec for rec in book["records"] if _repo_of(rec) == repo] if book["ok"] else []
    # Three buckets, decided once each: still owed work, ended, and a status this
    # page does not know. ``archived_at`` moves a row to "ended" whatever its
    # status says (ISS-195) - the archived rows are printed, not dropped.
    active = [rec for rec in rows if _open(rec)]
    ended = [rec for rec in rows
             if not _open(rec) and (rec["archived_at"]
                                    or rec["status"] in TERMINAL)]
    other = [rec for rec in rows
             if not _open(rec) and not rec["archived_at"]
             and rec["status"] not in TERMINAL]
    return {"ok": True, "warnings": list(data["warnings"]),
            "root": data["root"], "ledger": data["ledger"],
            "project": row, "active": _sorted(active), "terminal": _sorted(ended),
            "unknown_state": _sorted(other)}


def summary(ctx: dict, insp: dict) -> dict:
    """The project table, from a context already read."""
    listed = ctx["listed"]
    book = ctx["book"]
    groups = _group(book["records"]) if book["ok"] else {}
    rows = [_row(name, entry, groups, book)
            for name, entry in _listed(listed)]
    total = len(book["records"]) if book["ok"] else None
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(ctx["root"]),
        "ledger": {"ok": book["ok"], "code": book["code"], "path": book["path"],
                   "problem": book["problem"], "total": total},
        "listed": {"ok": bool(listed.get("ok")),
                   "path": listed.get("path") or "",
                   "problem": listed.get("problem") or ""},
        "projects": rows,
        # Every record the table does not show. ``None`` when the ledger itself
        # could not be read: an unknown total is not a zero remainder.
        "unattributed": (None if total is None
                         else total - sum(row["total"] for row in rows)),
    }


def _listed(listed: dict) -> list[tuple[str, dict]]:
    """``[(name, entry)]`` from the allowlist answer, or nothing when refused."""
    if not listed.get("ok"):
        return []
    return [(row["name"], row) for row in listed["rows"]]


def _open(rec: dict) -> bool:
    """Does this row still need work? ``archived_at`` wins, then ``status``.

    The ledger can hold a row whose ``status`` a gate will never move - a QA
    assignment has no verdict about itself - while ``archived_at`` records that
    the lifecycle ended (ISS-195). Counting the status alone showed five closed
    Issues as ``working`` for a day. A row with neither an ``archived_at`` nor a
    known status is not counted as open: it lands in ``unknown_state`` instead.
    """
    return closeout_mod.open_now(rec, NON_TERMINAL)


def _repo_of(rec: dict) -> str:
    return issuekey.split_key(rec.get("thread"))[0]


def _group(records: list[dict]) -> dict[str, list[int]]:
    """``repo -> record indices``, so attribution is computed once."""
    out: dict[str, list[int]] = {}
    for index, rec in enumerate(records):
        repo = _repo_of(rec)
        if not repo:
            continue
        out.setdefault(repo, []).append(index)
    return out


def _row(name: str, entry: dict, groups: dict, book: dict) -> dict:
    repo = issuekey.repo_full(entry.get("repo"))
    indices = groups.get(repo) or []
    records = [book["records"][index] for index in indices] if book["ok"] else []
    row = {
        "name": name,
        "repo": entry.get("repo") or "",
        "cwd": entry.get("cwd") or "",
        "mode": entry.get("mode") or "",
        "creation_mode": entry.get("creation_mode") or "",
        "at_mode": bool(entry.get("at_mode")),
        "declared_issues": int(entry.get("issues") or 0),
        # ``None`` means "not countable", never zero: the page prints 「—」.
        "in_flight": None,
        "total": None,
        "no_records": False,
        "stages": {label: None for _state, label in STAGES},
        "other": None,
        "last_activity_at": "",
        "last_activity": "",
    }
    if not book["ok"]:
        return row
    counts = {state: 0 for state in NON_TERMINAL}
    for rec in records:
        if _open(rec) and rec["status"] in counts:
            counts[rec["status"]] += 1
    row["total"] = len(records)
    row["no_records"] = not records
    row["in_flight"] = sum(counts.values())
    row["stages"] = {label: counts[state] for state, label in STAGES}
    row["other"] = sum(count for state, count in counts.items()
                       if state not in _NAMED)
    stamp = _newest(records)
    row["last_activity_at"] = stamp.isoformat() if stamp else ""
    row["last_activity"] = timefmt.local(row["last_activity_at"])
    return row


def _newest(records: list[dict]) -> datetime | None:
    """The newest parsed ``updated_at``; ``None`` when none parses."""
    best = None
    for rec in records:
        moment = _parse(rec.get("updated_at"))
        if moment is not None and (best is None or moment > best):
            best = moment
    return best


def _parse(raw) -> datetime | None:
    """Forwarder: parsing one stored stamp lives in :mod:`super_agent.timefmt`.

    One implementation, because the timeline (#152) compares the same strings
    and a second parser is how two pages start disagreeing about a ``Z``.
    """
    return timefmt.instant(raw)


def _sorted(records: list[dict]) -> list[dict]:
    """Newest first, by the parsed stamp; unparsable rows sort last."""
    def key(rec):
        moment = _parse(rec.get("updated_at"))
        return (moment is None, -(moment.timestamp()) if moment else 0.0)
    return sorted(records, key=key)


__all__ = ["INDEX_NAME", "NON_TERMINAL", "ROW_FIELDS", "STAGES", "TERMINAL",
           "context", "detail", "ledger", "ledger_path", "projects", "summary"]
