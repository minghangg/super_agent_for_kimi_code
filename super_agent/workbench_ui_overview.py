"""The global overview: what is in flight, what happened, is the engine well (#177).

Why this module exists
----------------------
``/`` answers 「现在什么需要我」 — three buckets of work waiting on a person. It
does not answer 「全局全项目近期发生了什么」, and that is the second question the
redesign asks for (W2): a reader who comes back after a night wants the whole
deployment on one screen, not one action list.

Four sections, one per paragraph of the ticket:

* **在飞总览** — every non-terminal assignment across every project, one row
  each: issue, project, stage, whose hands, and how long it has sat there.
* **近期动态** — closes, QA returns, arbitrations and rotations inside 24 h and
  7 d, counted from the records that own each fact.
* **健康角** — the engine verdict, the delivery alert, and the L3 debt line.
* **项目卡片** — one row per configured project: in flight, held, last activity.

Four rules decide the shape of everything below
-----------------------------------------------
**「在飞」 is :func:`super_agent.engine_parts.closeout.open_now`, not a status
test.** A closed issue's row keeps whatever status a gate left on it, and
counting the status alone showed five closed Issues as ``working`` for a day
(ISS-195). The project view, the backlog and the reporter all call the same
function; a fourth copy of that rule is how they drift apart.

**Each fact comes from the record that owns it.** Closes and QA returns are
events; an arbitration has **no** event of its own (``_maybe_arbitrate_review``
writes a PM frame and a ``route.decided`` row that a blocked verdict also
writes), so arbitrations are read from ``index.json``'s ``pm_frames`` keys with
the ``qa_arbitration:`` prefix. Reading them from ``route.decided`` would have
counted ordinary blocked verdicts as arbitrations.

**A window covers only what was read.** ``events.jsonl`` on the live deployment
is 26 270 rows across three segments; a bounded tail read cannot promise seven
days, so the answer carries ``oldest_at`` and ``complete`` and the page says
「只覆盖到 X」 rather than presenting a partial count as a total (#155).

**An unreadable source is ``None`` plus a reason, never ``0``.** Every count
here is ``None`` when its file could not be read, and the page prints 「—」. The
one deliberate ``None`` that is **not** a failure is the L3 debt: it is recorded
only as free text in ``monitor.log``, so this page reports 「未知」 with the
reason instead of counting substrings and calling it a number.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import assignments, issuekey, timefmt, workbench_ui_config
from . import workbench_ui_delivery as delivery_mod
from . import workbench_ui_health as health_mod
from . import workbench_ui_overview_activity as activity_mod
from . import workbench_ui_projects as projects_mod
from . import workbench_ui_view as view_mod
from .engine_parts import closeout as closeout_mod
from .github import cache as cache_mod

#: The section's own vocabulary lives beside its reader: the two windows, the
#: event families, the arbitration prefix and the sample size are all facts about
#: reading ``events.jsonl``, not about this page. Re-exported so a caller keeps
#: one import.
WINDOWS = activity_mod.WINDOWS
EVENT_FAMILIES = activity_mod.EVENT_FAMILIES
ARBITRATION_PREFIX = activity_mod.ARBITRATION_PREFIX
ACTIVITY_MAX_BYTES = activity_mod.MAX_BYTES
ACTIVITY_SCAN_ROWS = activity_mod.SCAN_ROWS
SAMPLE_PER_FAMILY = activity_mod.SAMPLE_PER_FAMILY
EVENTS_NAME = activity_mod.EVENTS_NAME

#: How many in-flight rows the overview prints. A deployment with 300 live
#: assignments gets the first 300 by age; the project view has the full table.
INFLIGHT_LIMIT = 60

#: Chinese names for the stages the project table does not already label. The
#: four it does label come from :data:`workbench_ui_projects.STAGES` — a second
#: spelling of 「等 QA」 is how one stage starts reading as two.
EXTRA_STATUS_LABELS = {
    "blocked": "卡人工",
    "waiting_person": "等人工",
    "queued": "排队",
    "waiting_release": "待发版",
}


def overview(insp: dict, *, now: datetime | None = None,
             root_override: Path | None = None) -> dict:
    """Everything the overview page shows; never raises, never writes.

    ``now`` is injectable so a case can place a fixture in a window instead of
    waiting for the clock; ``root_override`` exists for the same reason.
    """
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(root_override or ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    moment = now or datetime.now(timezone.utc)
    ctx = projects_mod.context(insp)
    ctx["root"] = root
    book = ctx["book"]
    summary = projects_mod.summary(ctx, insp)
    labels = _labels(root, doc, cfg)
    index_doc = _index_document(root, doc, cfg)
    out = {
        "ok": True,
        "warnings": [line for line in (problem,) if line],
        "root": str(root),
        "now": moment.isoformat(),
        "now_local": timefmt.local(moment.isoformat()),
        "ledger": dict(summary["ledger"]),
        "inflight": _inflight(book, moment),
        "projects": summary["projects"],
        "unattributed": summary["unattributed"],
        "held": _held(book, labels, index_doc, ctx["listed"]),
        "activity": activity_mod.activity(root, doc, cfg, moment, index_doc),
        "health": _health(root, ev, doc, cfg, problem),
    }
    return out


# ------------------------------------------------------------------ in flight
def _inflight(book: dict, now: datetime) -> dict:
    """Live assignments, oldest activity first; ``ok=False`` when unreadable."""
    if not book["ok"]:
        return {"ok": False, "path": book["path"], "problem": book["problem"],
                "total": None, "rows": [], "shown": 0, "truncated": 0}
    rows = [rec for rec in book["records"]
            if closeout_mod.open_now(rec, assignments.ACTIVE_STATES)]
    rows.sort(key=_oldest_first)
    shown = rows[:INFLIGHT_LIMIT]
    return {"ok": True, "path": book["path"], "problem": "",
            "total": len(rows), "rows": [_inflight_row(rec, now) for rec in shown],
            "shown": len(shown), "truncated": len(rows) - len(shown)}


def _inflight_row(rec: dict, now: datetime) -> dict:
    """One assignment as the table prints it, with its quiet time already measured."""
    thread = str(rec.get("thread") or "")
    stamp = timefmt.instant(rec.get("updated_at"))
    quiet = None if stamp is None else max(0.0, (now - stamp).total_seconds())
    return {
        "id": str(rec.get("id") or ""),
        "thread": thread,
        "issue": issuekey.issue_number(thread),
        "repo": issuekey.split_key(thread)[0],
        "role": str(rec.get("role") or ""),
        "status": str(rec.get("status") or ""),
        "state_label": status_label(rec.get("status")),
        "session_key": str(rec.get("session_key") or ""),
        "updated_at": str(rec.get("updated_at") or ""),
        "updated_local": timefmt.local(rec.get("updated_at")),
        "quiet_s": quiet,
    }


def status_label(status) -> str:
    """The stage in words: the project table's four, then this module's four.

    Public because the per-project page (#178) labels the same states, and two
    spellings of 「等 QA」 on two pages is the drift
    :data:`workbench_ui_projects.STAGES` exists to prevent.
    """
    text = str(status or "")
    known = dict(projects_mod.STAGES)
    return known.get(text) or EXTRA_STATUS_LABELS.get(text) or (text or "—")


def _oldest_first(item: dict) -> tuple:
    """Longest quiet first; an unknown stamp sorts last, never to the top."""
    moment = timefmt.instant(item.get("updated_at"))
    return (moment is None, moment.timestamp() if moment else 0.0)


# ---------------------------------------------------------------------- health
def _health(root: Path, ev: dict, doc: dict, cfg, problem: str) -> dict:
    """The engine verdict, the delivery alert, and the debt line."""
    engine = view_mod.engine(root, doc, cfg, problem)
    block = health_mod.engine_block(root, ev, engine)
    alert = delivery_mod.alert(root, doc, cfg)
    return {"engine": block, "delivery": alert, "debt": DEBT_UNKNOWN}


#: What the L3-debt row says, and why it is not a number. ``supervisor.md`` §5
#: records each owed small ticket as a sentence in ``monitor.log``; there is no
#: field to count, and a substring count over prose would be a guess wearing a
#: number's clothes (#155).
DEBT_UNKNOWN = {
    "count": None,
    "reason": ("L3 欠账只记在 monitor.log 的自由文本里，没有可解析的字段；"
               "本页不给数字，去 <code>monitor.log</code> 搜「L3 欠账」。"),
}


# -------------------------------------------------------------------- projects
def _labels(root: Path, doc: dict, cfg) -> dict:
    """``{ok, at, labels}`` from the label cache the engine already keeps.

    The cache is a read-through mirror written after a successful listing, so it
    is a fact as of ``at``. Absent, the page has no held count — not zero.
    """
    directory = workbench_ui_config.runtime_dir(root, doc, cfg,
                                                cache_mod.CACHE_DIR)
    if directory is None:
        return {"ok": False, "at": "", "problem":
                f"找不到 {cache_mod.CACHE_DIR}/：标签缓存还没建立", "labels": {}}
    labels = cache_mod.read_labels(directory)
    if not labels:
        return {"ok": False, "at": "", "problem":
                f"{cache_mod.CACHE_DIR}/labels.json 读不出或为空：" +
                "挂起数不可知（不等于 0）", "labels": {}}
    return {"ok": True, "at": _cache_age(directory), "problem": "",
            "labels": labels}


def _cache_age(directory: Path) -> str:
    """When the listing behind the label cache was fetched, local, or ``""``."""
    import json

    try:
        raw = json.loads((Path(directory) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    stamp = raw.get("fetched_at") if isinstance(raw, dict) else None
    return timefmt.epoch(stamp)


def _held(book: dict, labels: dict, index: dict, listed: dict) -> dict:
    """``{ok, at, problem, by_repo, unattributed, total}`` for ``stage:on-hold``.

    A held issue is attributed to a project in two steps, and the second one is
    not optional: the assignment ledger only knows issues that have had work, so
    a freshly held ticket has no assignment at all. Falling back to the index's
    own ``issues`` table — keyed ``owner/repo#N`` — is what keeps 「挂起数」 from
    reading 0 for a project whose every held issue never started. Neither source
    naming the issue leaves it **unattributed**, printed apart rather than
    guessed into a project.

    ``by_repo`` is seeded with the allowlist's repositories at 0: a project with
    no held issue really is 0, and only an unreadable cache is 「—」.
    """
    from . import issue_transport

    if not labels["ok"]:
        return {"ok": False, "at": "", "problem": labels["problem"],
                "by_repo": {}, "unattributed": None, "total": None}
    held = {number for number, items in labels["labels"].items()
            if any(str(item.get("name") or "") == issue_transport.HOLD_LABEL
                   for item in items if isinstance(item, dict))}
    owners = _issue_repos(book, index)
    if owners is None:
        return {"ok": False, "at": labels["at"],
                "problem": "台账读不出：挂起单无法归属项目",
                "by_repo": {}, "unattributed": None, "total": len(held)}
    by_repo: dict[str, int] = {
        issuekey.repo_full(row.get("repo")).lower(): 0
        for row in (listed.get("rows") or []) if row.get("repo")}
    unattributed = 0
    for number in held:
        known = owners.get(number) or set()
        if len(known) == 1:
            repo = next(iter(known))
            by_repo[repo] = by_repo.get(repo, 0) + 1
        else:
            # No record names this issue, or two repositories use one number:
            # the cache cannot say which project either way.
            unattributed += 1
    return {"ok": True, "at": labels["at"], "problem": "", "by_repo": by_repo,
            "unattributed": unattributed, "total": len(held)}


def issue_repos(index_doc: dict) -> dict[int, set[str]]:
    """``issue number -> repositories`` from one ``index.json`` document.

    Public because two pages now ask the same question: which project does this
    bare issue number belong to? ``labels.json`` is keyed by number alone, so a
    page that claims a held ticket must answer it through the ledger — and a
    second implementation is how two pages start attributing one number
    differently (QA cid 7382519374 P0-1).

    ``index_doc`` is :func:`super_agent.workbench_index.document`'s answer. An
    unreadable document answers ``None`` rather than ``{}``: an empty map would
    turn every held ticket into an unattributed one, which reads as a fact.
    """
    if not index_doc.get("ok"):
        return None
    from . import workbench_index as index_mod

    out: dict[int, set[str]] = {}
    for name in ("assignments", "issues"):
        records, _problem = index_mod.table(index_doc["raw"], name)
        values = (index_mod.records(records or {}) if name == "assignments"
                  else [{"thread": key} for key in (records or {})])
        _absorb(out, [rec.get("thread") for rec in values])
    return out


def _issue_repos(book: dict, index: dict) -> dict[int, set[str]] | None:
    """``issue number -> repositories`` from the ledger and its issues table.

    Kept for :func:`_held`, which already holds the ledger rows and the index
    document separately; :func:`issue_repos` is the same join for a caller that
    owns only the document.
    """
    if not book["ok"]:
        return None
    out: dict[int, set[str]] = {}
    _absorb(out, [rec.get("thread") for rec in book["records"]])
    for key in _issue_keys(index):
        _absorb(out, [key])
    return out


def _absorb(out: dict[int, set[str]], threads) -> None:
    """Add each thread's repository half under its issue number."""
    for thread in threads:
        repo, number = issuekey.split_key(thread)
        if repo and number is not None:
            out.setdefault(number, set()).add(repo.lower())


def _issue_keys(index: dict) -> list[str]:
    """The ``issues`` table's keys, or nothing when it is absent or malformed."""
    from . import workbench_index as index_mod

    table, _problem = index_mod.table(index.get("raw") or {}, "issues")
    if not isinstance(table, dict):
        return []
    return [str(key) for key in table]


def _index_document(root, doc: dict, cfg) -> dict:
    """``index.json`` opened once per request, for the two sections that need it."""
    from . import workbench_index as index_mod

    return index_mod.document(root, doc, cfg)


__all__ = [
    "ACTIVITY_MAX_BYTES",
    "ACTIVITY_SCAN_ROWS",
    "ARBITRATION_PREFIX",
    "DEBT_UNKNOWN",
    "EVENTS_NAME",
    "EVENT_FAMILIES",
    "EXTRA_STATUS_LABELS",
    "INFLIGHT_LIMIT",
    "SAMPLE_PER_FAMILY",
    "WINDOWS",
    "overview",
]
