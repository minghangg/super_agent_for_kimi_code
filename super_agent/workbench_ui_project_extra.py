"""Leftovers, work in hand and recent closes for one project (#178 W3).

Why a module of its own
-----------------------
``/projects`` (#148) answered 「这个项目有几张单在跑、卡在哪一步」. It did not
answer 「这个项目还欠着哪些单、最近关了哪些」, and those two questions read the
ledger differently: work in hand is one assignment per row, while a leftover is
one **issue** that may hold no assignment at all.

Four rules decide the shape of everything below.

* **A leftover is an issue, not an assignment.** The ledger's ``assignments``
  table only knows issues that have had work. A freshly held ticket — which is
  exactly what 「挂起」 means — has none, so the issue set comes from the
  ``issues`` table and is joined to the assignments, never the other way round.
* **Three independent triggers, any one of which makes a leftover.** The
  ``stage:on-hold`` label, an issue quiet for longer than ``leftover_days``, and
  an L3 debt mark. They are stated apart on the page so a reader can tell which
  one fired; a single 「遗留」 flag would hide that.
* **A closed thread is closed by the reconcile, not by an assignment status.**
  ``close_reconcile[thread].status == "completed"`` is the engine's own record
  that the close conditions held. Reading a row's ``status`` instead would call
  a re-opened issue closed and a closed one live.
* **The ledger keeps no closing comment id.** ``close_reconcile`` stamps the
  times and the conditions, not the comment; so the cid this page links is the
  **PM verdict** that preceded the close, and the page says so rather than
  printing a delivery cid and calling it the close (fail_loud §三: 分得清
  「没有」与「出错」).

Nothing here writes, and nothing here calls GitHub: every fact is a file the
engine already wrote.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import issuekey, timefmt
from . import workbench_index as index_mod
from . import workbench_ui_backlog as backlog_mod
from . import workbench_ui_project_events as events_mod
from . import workbench_ui_project_sources as sources_mod
from . import workbench_ui_projects as projects_mod
from .engine_parts import closeout as closeout_mod

#: The three facts about **where a trigger comes from** live in
#: :mod:`super_agent.workbench_ui_project_sources` — N's document, the label
#: cache, and the hold label — re-exported so a caller keeps one import.
DEFAULT_LEFTOVER_DAYS = sources_mod.DEFAULT_LEFTOVER_DAYS
DAYS_RANGE = sources_mod.DAYS_RANGE
SECTION = sources_mod.SECTION
DAYS_KEY = sources_mod.DAYS_KEY
HOLD_LABEL = sources_mod.HOLD_LABEL
config_days = sources_mod.config_days
held = sources_mod.held

#: How far back 「近期已关」 looks. The ticket's own number.
RECENT_CLOSE_DAYS = 7

#: What the L3-debt column prints. ``supervisor.md`` §5 records each owed small
#: ticket as prose in ``monitor.log``; there is no field to count, and a
#: substring count would be a guess wearing a number's clothes (#155, #177).
DEBT_NOTE = "L3 欠账只记在 monitor.log 的自由文本里，本页不给数字"


def build(insp: dict, name: str, *, now: datetime | None = None) -> dict:
    """The three groups plus each issue's newest event; never raises, never writes."""
    if not insp.get("ok"):
        return _failed(insp)
    ctx = projects_mod.context(insp)
    data = projects_mod.summary(ctx, insp)
    row = _row_of(data, name)
    if row is None:
        return _unknown(data, name)
    return _grouped(ctx, data, row, now)


def page_view(insp: dict, name: str, *, now: datetime | None = None) -> dict:
    """What ``/projects/<name>`` renders: the #148 rows **and** the #178 groups.

    One read of the allowlist and the ledger for both halves. Calling
    :func:`super_agent.workbench_ui_projects.detail` and then :func:`build`
    separately would parse ``index.json`` twice per request for one page, and
    the two parses are exactly how a page starts disagreeing with itself about
    a file the engine rewrites every round.
    """
    if not insp.get("ok"):
        return _failed(insp)
    ctx = projects_mod.context(insp)
    data = projects_mod.summary(ctx, insp)
    row = _row_of(data, name)
    if row is None:
        return _unknown(data, name)
    view = projects_mod.detail_rows(ctx, data, row)
    view.update(_grouped(ctx, data, row, now))
    # The held and pending halves ride on the six rows already read (#181): a
    # badge that re-globbed the question directory per row would answer "how
    # many questions" from a second moment of the same files.
    from . import workbench_ui_questions as questions_mod

    view["questions"] = questions_mod.for_project(ctx["root"], row["repo"])
    return view


def _failed(insp: dict) -> dict:
    return {"ok": False, "code": insp.get("code"),
            "errors": list(insp["errors"]),
            "warnings": list(insp.get("warnings") or [])}


def _row_of(data: dict, name: str) -> dict | None:
    return next((item for item in data["projects"] if item["name"] == name), None)


def _unknown(data: dict, name: str) -> dict:
    known = "、".join(item["name"] for item in data["projects"]) or "（无）"
    return {"ok": False, "code": "project_unknown",
            "errors": [f"allowlist 里没有项目 {name!r}；现有：{known}"],
            "warnings": []}


def _grouped(ctx: dict, data: dict, row: dict, now: datetime | None) -> dict:
    """The grouping half, from a context and a summary already read."""
    moment = now or datetime.now(timezone.utc)
    root = Path(ctx["root"])
    days, days_problem = config_days(root)
    labels = held(root, ctx["doc"], ctx["cfg"])
    index_doc = index_mod.document(root, ctx["doc"], ctx["cfg"])
    out = {"days": days, "recent_days": RECENT_CLOSE_DAYS,
           "now": moment.isoformat(), "debt_note": DEBT_NOTE,
           "held": {"ok": labels["ok"], "at": labels["at"],
                    "problem": labels["problem"], "count": None},
           "work": [], "leftovers": [], "closed": [], "timeline": [],
           "notes": []}
    if days_problem:
        out["notes"].append(f"{days_problem}；按默认 {DEFAULT_LEFTOVER_DAYS} 天判定")
    if not index_doc["ok"]:
        out["notes"].append(index_doc["problem"])
        return out
    raw = index_doc["raw"]
    repo = issuekey.repo_full(row["repo"])
    issues, issues_problem = index_mod.table(raw, "issues")
    if issues is None:
        out["notes"].append(issues_problem or "index.json 没有 issues 表")
        return out
    # The cache names a repository (or, for an older snapshot, the deployment
    # polls exactly one); the ledger only supplements it. A held ticket is never
    # triaged, so the ledger cannot place exactly the tickets this page exists
    # for — letting it veto them deleted seven of eleven live rows (QA 7383222403).
    labels = dict(labels, project_repo=repo,
                  polled=sources_mod.polled_repo(root, _listed(ctx)))
    threads, unattributed = sources_mod.threads(raw, repo, labels, index_doc)
    out["held"]["unattributed"] = (
        None if not labels["ok"] else len(unattributed))
    witnesses = backlog_mod.witnesses_of(raw)
    in_flight = _in_flight(raw, repo, moment, witnesses)
    closed = _closed(raw, repo, moment)
    out["closed"] = [r for r in closed if r["recent"]]
    out["work"] = in_flight
    leftovers = _leftovers(threads, in_flight, closed, witnesses, labels, days,
                           moment)
    out["leftovers"] = leftovers
    out["timeline"] = _timeline(in_flight, leftovers, out["closed"], threads,
                                witnesses)
    if labels["ok"]:
        out["held"]["count"] = len([r for r in leftovers if r["held"]])
    if unattributed:
        out["notes"].append(
            f"{len(unattributed)} 张挂起单的来源仓无法确定（缓存没有记录来源仓，"
            f"且本部署轮询多个项目）："
            f"{'、'.join('#' + str(n) for n in unattributed[:8])}"
            f"{'…' if len(unattributed) > 8 else ''}，未计入本页。")
    return out


def _listed(ctx: dict) -> dict:
    """The allowlist's answer: ``{ok, path, problem, rows}``, from the context."""
    return ctx.get("listed") or {}


# ------------------------------------------------------------------- readers
def state_label(status) -> str:
    """One stage in words, from the overview's one spelling.

    A second table of 「等 QA」/「等需求」 here would let one stage read as two
    on two pages, which is the drift :data:`workbench_ui_projects.STAGES` was
    introduced to stop.
    """
    from .workbench_ui_overview import status_label

    return status_label(status)


def _in_flight(raw: dict, repo: str, now: datetime,
               witnesses: dict | None = None) -> list[dict]:
    """One row per live assignment, with who holds it and how long it has sat.

    The quiet time uses the same four witnesses as the backlog, not the row's own
    ``updated_at``: a re-dispatched thread keeps an old cancelled row beside the
    new one, and judging the live row by itself reported 28 of 62 assignments as
    stalled while the engine was routing that thread daily (QA P1-2, #152).
    """
    witnesses = witnesses or {}
    table, _problem = index_mod.table(raw, "assignments")
    out = []
    for rec in index_mod.records(table or {}):
        if not closeout_mod.open_now(rec, projects_mod.NON_TERMINAL):
            continue
        thread = index_mod.thread_of(rec.get("thread"))
        if not thread or issuekey.split_key(thread)[0].lower() != repo.lower():
            continue
        best = _idle_at(thread, {"last_event_ts": rec.get("updated_at")}, witnesses)
        out.append({"thread": thread,
                    "issue": issuekey.issue_number(thread),
                    "role": str(rec.get("role") or ""),
                    "status": str(rec.get("status") or ""),
                    "state_label": state_label(rec.get("status")),
                    "session_key": str(rec.get("session_key") or ""),
                    "updated_at": str(rec.get("updated_at") or ""),
                    "updated_local": timefmt.local(rec.get("updated_at")),
                    "idle_days": _days(now, best)})
    out.sort(key=lambda item: (-(item["idle_days"] or 0.0), item["thread"]))
    return out


def _closed(raw: dict, repo: str, now: datetime) -> list[dict]:
    """Threads the reconcile marked complete, with the verdict cid that preceded it."""
    table, _problem = index_mod.table(raw, "close_reconcile")
    verdicts, _problem = index_mod.table(raw, "pm_verdicts")
    out = []
    for key, rec in sorted((table or {}).items()):
        if not isinstance(rec, dict) or str(rec.get("status") or "") != "completed":
            continue
        thread = index_mod.thread_of(key)
        if not thread or issuekey.split_key(thread)[0].lower() != repo.lower():
            continue
        stamp = rec.get("checked_at") or rec.get("first_checked_at")
        cid = None
        verdict = (verdicts or {}).get(thread)
        if isinstance(verdict, dict) and verdict.get("comment_id"):
            cid = int(verdict["comment_id"])
        days = _days(now, stamp)
        out.append({"thread": thread, "issue": issuekey.issue_number(thread),
                    "closed_at": str(stamp or ""),
                    "closed_local": timefmt.local(stamp),
                    "cid": cid, "idle_days": days,
                    "recent": days is not None and days <= RECENT_CLOSE_DAYS})
    out.sort(key=lambda item: item["closed_at"], reverse=True)
    return out


def _leftovers(threads: dict[str, dict], live: list[dict], closed: list[dict],
               witnesses: dict, cache: dict, days: int,
               now: datetime) -> list[dict]:
    """Open issues that are held, quiet, or owe an L3 run.

    「Still open」 has two witnesses and the page uses whichever it has:

    * the reconcile's ``completed`` record — the engine's own statement that the
      close conditions held;
    * the label cache, **when its listing covered every open issue and came from
      this repository** — those are the threads closed before
      ``close_reconcile`` existed, which is 15 of 19 rows the live deployment
      measured. All three conditions are needed: a one-page listing cannot
      answer the question, and another repository's listing answers it about
      the wrong issues (QA 7383222403 P1-1).
    """
    busy = {row["thread"] for row in live}
    # Only a **recent** close rules out a leftover. ``close_reconcile`` keeps a
    # ``completed`` row for every thread it ever reconciled, so a re-opened
    # issue — and the held tickets of #170/179-182/189/193, all of which were
    # previously closed — would be excluded by an all-time set.
    ended = {row["thread"] for row in closed if row["recent"]}
    known_open = cache.get("open_numbers") or set()
    # The bare numbers are this project's only when the cache came from this
    # project's repository. Without this the listing silently closed another
    # repository's issues: `beta`'s 32-day-old ticket vanished because the
    # engine polls `alpha` (QA 7383222403 P1-1).
    source = str(cache.get("repo") or cache.get("polled") or "").strip().lower()
    mine = str(cache.get("project_repo") or "").lower()
    ours = source == mine
    # The held set is as attributable as the listing it came from. A number being
    # in it says nothing about *this* project unless the cache is this project's:
    # `beta#3` was reported held because `alpha`'s snapshot lists a 「3」 (QA
    # 7383222403 P0-2). `threads()` already refused to synthesise a thread for
    # another repository's numbers, so what survives to here is this project's.
    held_here = (cache.get("numbers") or set()) if ours else set()
    trust_open = ours and bool(cache.get("complete"))
    out = []
    for thread, rec in threads.items():
        if thread in busy or thread in ended:
            continue
        number = issuekey.issue_number(thread)
        if trust_open and number not in known_open:
            continue
        quiet = _idle_days(thread, rec, witnesses, now)
        is_held = number in held_here
        if not is_held and (quiet is None or quiet <= days):
            continue
        out.append({"thread": thread, "issue": number,
                    "title": str(rec.get("title") or ""),
                    "engine_state": str(rec.get("state") or ""),
                    "held": is_held, "idle_days": quiet,
                    "last": events_mod.newest(thread, rec, witnesses)})
    out.sort(key=lambda item: (not item["held"], -(item["idle_days"] or 0.0)))
    return out


def _timeline(live: list[dict], leftovers: list[dict], closed: list[dict],
              threads: dict[str, dict], witnesses: dict) -> list[dict]:
    """One row per issue: which group it is in, and its newest event.

    The ticket asks for 「每单最近一条事件（收口／退回／仲裁／告警）一行」. This
    is the project-dimension answer; #152's timeline page stays the one-issue
    view, so the two do not compete (边界).
    """
    seen: dict[str, dict] = {}
    for group, rows in (("工作单", live), ("遗留单", leftovers), ("近期已关", closed)):
        for row in rows:
            thread = row["thread"]
            if thread in seen:
                continue
            rec = threads.get(thread) or {}
            newest = events_mod.newest(thread, rec, witnesses)
            seen[thread] = {"thread": thread, "issue": row["issue"], "group": group,
                            "kind": newest["kind"], "text": newest["text"],
                            "at": newest["at"], "at_local": newest["at_local"],
                            "cid": newest["cid"]}
    rows = list(seen.values())
    # Newest first, and an unknown time sorts **last**: `reverse=True` on a
    # `not at_local` flag would sort the blanks to the top, which is how nine
    # 「—」 rows took the first screen of the live page (QA 7382519374 P1-1).
    rows.sort(key=lambda item: item["at"] or "", reverse=True)
    rows.sort(key=lambda item: not item["at_local"])
    return rows


def _idle_days(thread: str, rec: dict, witnesses: dict, now: datetime) -> float | None:
    """Days since the newest witness for this thread, or ``None`` when unknown."""
    best = _idle_at(thread, rec, witnesses)
    return _days(now, best)


def _idle_at(thread: str, rec: dict, witnesses: dict) -> str:
    """The newest instant this thread was touched, as text; ``""`` if unknown.

    Same four witnesses as the backlog (:func:`workbench_ui_backlog.witnesses_of`),
    so 「多久没动」 cannot mean two things on two pages.
    """
    best, best_at = "", None
    for item in [{"at": str(rec.get("last_event_ts") or "")}] + (witnesses.get(thread) or []):
        moment = timefmt.instant(item.get("at"))
        if moment is not None and (best_at is None or moment > best_at):
            best, best_at = str(item["at"]), moment
    return best


def _days(now: datetime, stamp) -> float | None:
    """``now - stamp`` in days, or ``None`` when the stamp does not parse."""
    moment = timefmt.instant(stamp)
    if moment is None:
        return None
    return max(0.0, (now - moment).total_seconds() / 86400)


# ------------------------------------------------------------------ timeline
def api_detail(insp: dict, query: str = "") -> dict:
    """The registry row's view: one project's groups as JSON (``?name=``)."""
    from . import workbench_ui_query as query_mod

    name = query_mod.value(query, "name")
    if not name:
        return {"ok": False, "code": "name_missing",
                "errors": ["缺少 ?name=<项目短名>"], "warnings": []}
    return build(insp, name)


__all__ = ["DAYS_KEY", "DAYS_RANGE", "DEBT_NOTE", "DEFAULT_LEFTOVER_DAYS",
           "HOLD_LABEL", "RECENT_CLOSE_DAYS", "SECTION", "api_detail", "build",
           "config_days", "held", "page_view", "state_label"]
