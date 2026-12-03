"""Backlog and stall: which non-terminal assignment has been quiet longest (#152 A5).

Why a module of its own
-----------------------
The timeline answers "what happened to this issue"; the backlog answers "whose
issue has stopped moving", per project, and its judgement is about **time**. The
two share a file and nothing else: the timeline sorts events, the backlog picks
one witness per assignment. Measured at 363 logic lines together, which is over
this repository's 300-line target — the split is the target doing its job, not a
fragment ([worker.md §3.2]: the module carries one class of function, is called
from the page, and has its own cases).

Three rules:

* **The stall is decided by the last activity.** The newest of the assignment's
  ``updated_at``, a route on its thread, a frame on its thread, and a reconcile
  check is the answer. ``created_at`` is published beside it **as a contrast** —
  judging by "when work began" is the误报 the scout report and the watch list both
  name (硬判据 3).
* **An unreadable ledger lists no rows but still lists every project.** A page
  with no project at all would say 「没有在飞单」 about a deployment nobody could
  measure (硬判据 4).
* **A silence that cannot be computed is not a stall.** It sorts last and prints
  「—」: unknown is not zero here either.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import assignments, issuekey, timefmt, workbench_ui_config
from . import workbench_index as index_mod
from .engine_parts import closeout

#: A non-terminal assignment quiet for longer than this is reported as stalled.
#: One day, for the same reason ``reporter.ITEM_STALE_S`` is one day: the engine
#: polls every ``github.poll_interval_s`` (60 s in the live deployment), so a day
#: of silence on a live assignment is 1440 missed rounds — long past 「正常长跑」,
#: which still leaves a route or an ``updated_at`` behind every round it runs.
IDLE_STALL_S = 24 * 3600

#: Tables whose records stamp a thread and therefore witness activity. Every one
#: of them carries ``thread`` except ``close_reconcile``, which is keyed by the
#: thread itself; ``assignments`` is read apart because the question there is
#: 「这一条更新过没有」 rather than 「这条单更新过没有」.
WITNESS_TABLES = ("routes", "pm_frames", "release_frames", "supervisor_routes",
                  "at_frames", "pm_verdicts", "at_verdicts")


def backlog(insp: dict, *, now: datetime | None = None) -> dict:
    """A5: per project, the non-terminal assignments quiet the longest."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, _problem = workbench_ui_config.document(cfg)
    ctx = {"root": root,
           "listed": workbench_ui_config.projects(root, doc, cfg),
           "index": index_mod.document(root, doc, cfg)}
    moment = now or datetime.now(timezone.utc)
    out = {"ok": True, "warnings": list(insp.get("warnings") or []),
           "root": str(ctx["root"]), "stall_after_s": IDLE_STALL_S,
           "projects": [], "unattributed": [],
           "index": {"ok": ctx["index"]["ok"], "path": ctx["index"]["path"],
                     "problem": ctx["index"]["problem"]}}
    table, problem = (index_mod.table(ctx["index"]["raw"], "assignments")
                      if ctx["index"]["ok"] else (None, ctx["index"]["problem"]))
    if table is None:
        # Still list every configured project, with no rows: the project exists,
        # the ledger is what could not be read, and a page with no project at all
        # would say 「没有在飞单」 about a deployment nobody could measure.
        out["index"]["problem"] = problem
        out["index"]["ok"] = False
        for name, entry in _listed(ctx["listed"]):
            out["projects"].append({"name": name,
                                    "repo": issuekey.repo_full(entry.get("repo")),
                                    "rows": []})
        return out
    witnesses = witnesses_of(ctx["index"]["raw"])
    groups: dict[str, list[dict]] = {}
    for rec in index_mod.records(table):
        if not closeout.open_now(rec, assignments.ACTIVE_STATES):
            continue
        repo = issuekey.split_key(rec.get("thread"))[0]
        groups.setdefault(repo, []).append(row(rec, witnesses, moment))
    for name, entry in _listed(ctx["listed"]):
        repo = issuekey.repo_full(entry.get("repo"))
        out["projects"].append({
            "name": name, "repo": repo,
            "rows": sorted(groups.pop(repo, []), key=sleep_first),
        })
    for repo, rows in groups.items():
        out["unattributed"].extend(
            {**item, "repo": repo} for item in sorted(rows, key=sleep_first))
    return out


def witnesses_of(raw: dict) -> dict[str, list[dict]]:
    """``thread -> [{at, source}]`` from every witness in the document.

    Three routes in, because three shapes exist and each was missed by a reader
    that only looked at one:

    * a table whose records carry ``thread`` (routes, frames, verdicts, …);
    * ``close_reconcile``, keyed by the thread, stamping ``checked_at``;
    * **every other assignment on the same thread** — the QA return's P1-2: an
      issue that changed worker keeps an old ``cancelled`` row and a new one, so
      judging one row by its own ``updated_at`` reported 28 of 62 live
      assignments as stalled while the engine was routing that thread daily.

    ``needs_person_resolved`` is deliberately **not** a witness: it is keyed
    ``<thread>|<cid>`` and records a *resolution by a person*, which says the
    opposite of activity — a thread whose entries have all been resolved is one
    nobody is working on.
    """
    out: dict[str, list[dict]] = {}
    for name in WITNESS_TABLES:
        table, _problem = index_mod.table(raw, name)
        for rec in index_mod.records(table or {}):
            thread = index_mod.thread_of(rec.get("thread"))
            if thread:
                out.setdefault(thread, []).append(
                    {"at": str(rec.get("at") or ""), "source": name})
    table, _problem = index_mod.table(raw, "close_reconcile")
    for key, rec in sorted((table or {}).items()):
        if isinstance(rec, dict) and rec.get("checked_at"):
            thread = index_mod.thread_of(key)
            if thread:
                out.setdefault(thread, []).append(
                    {"at": str(rec["checked_at"]), "source": "close_reconcile"})
    table, _problem = index_mod.table(raw, "assignments")
    for rec in index_mod.records(table or {}):
        thread = index_mod.thread_of(rec.get("thread"))
        if thread:
            out.setdefault(thread, []).append(
                {"at": str(rec.get("updated_at") or ""),
                 "source": "assignments"})
    return out


def row(rec: dict, witnesses: dict, now: datetime) -> dict:
    """One assignment, with its newest witness and how long it has been quiet.

    ``last_activity_source`` names **which** witness won, so a reader can tell
    「这条 assignment 自己更新过」 from 「同一张单上有别的活动」. The second case is
    the one that stops a re-worker thread from reading as stalled.
    """
    thread = index_mod.thread_of(rec.get("thread"))
    candidates = [{"at": str(rec.get("updated_at") or ""), "source": "updated_at"}]
    candidates.extend(witnesses.get(thread) or [])
    best, best_at = "", None
    for item in candidates:
        moment = timefmt.instant(item["at"])
        if moment is None:
            continue
        if best_at is None or moment > best_at:
            best, best_at = item["source"], moment
    idle = None if best_at is None else max(0.0, (now - best_at).total_seconds())
    return {
        "id": str(rec.get("id") or ""),
        "thread": thread,
        "role": str(rec.get("role") or ""),
        "status": str(rec.get("status") or ""),
        "session_key": str(rec.get("session_key") or ""),
        "created_at": str(rec.get("created_at") or ""),
        "created_local": timefmt.local(rec.get("created_at")),
        "last_activity_at": best_at.isoformat() if best_at else "",
        "last_activity": timefmt.local(best_at.isoformat() if best_at else ""),
        "last_activity_source": best,
        "idle_s": idle,
        "stalled": bool(idle is not None and idle > IDLE_STALL_S),
    }


def sleep_first(item: dict) -> tuple:
    """Longest quiet first; an unknown idle sorts last, never to the top."""
    idle = item.get("idle_s")
    return (idle is None, -(idle or 0.0))


def _listed(listed: dict) -> list[tuple[str, dict]]:
    if not listed.get("ok"):
        return []
    return [(item["name"], item) for item in listed["rows"]]


__all__ = ["IDLE_STALL_S", "WITNESS_TABLES", "backlog", "row", "sleep_first",
           "witnesses_of"]
