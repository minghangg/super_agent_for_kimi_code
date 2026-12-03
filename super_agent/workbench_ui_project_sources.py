"""Where the per-project grouping's facts come from, and what a missing one means (#178).

Why a module of its own
-----------------------
Two of the three leftover triggers are read from files whose absence has a
specific meaning, and each meaning is a sentence a reader must get right:

* **N comes from ``config/workbench_ui.json``.** The workbench page already
  reads that document for the standing password (#176), and a second reader for
  the same file is where the two start disagreeing about whether a broken file
  is 「empty」 or 「refused」. So :func:`config_days` reuses that reader.
* **``stage:on-hold`` comes from the label cache**, not from the ledger. The
  ledger's ``issues`` table carries state and title; it does not carry labels,
  so a held ticket — the very ticket this feature exists to surface — would be
  invisible to a reader that only looked there.

Both answer ``(default, problem)`` / ``ok=False`` with a reason rather than an
empty answer: an unreadable label cache is 「不知道有没有挂起单」, which is not
「没有挂起单」, and the page prints 「—」 for it.
"""
from __future__ import annotations

from pathlib import Path

from . import issue_transport, timefmt, workbench_ui_config
from . import workbench_ui_auth as auth_mod
from .github import cache as cache_mod

#: How long an issue may stay quiet before it counts as a leftover. The ticket
#: asks for 7 days and a configurable N; the range below is what the page
#: accepts, so a typo in the file is a refusal rather than a silent clamp.
DEFAULT_LEFTOVER_DAYS = 7
DAYS_RANGE = (1, 365)

#: The section and key the deployment writes N under. Same document, same
#: section as the standing password (#176).
SECTION = auth_mod.SECTION
DAYS_KEY = "leftover_days"

#: The label that means 「这张单挂了」. Referenced from the module that owns it
#: rather than restated: ``issue_transport`` imports no HTTP client (measured —
#: ``urllib.request`` and ``http.client`` stay out of ``sys.modules``), which is
#: exactly why the overview page imports it too (QA cid 7382519374 P2).
HOLD_LABEL = issue_transport.HOLD_LABEL


def config_days(root) -> tuple[int, str]:
    """``(days, problem)`` for N, read from ``config/workbench_ui.json``."""
    doc, problem = auth_mod.document(root)
    if problem:
        return DEFAULT_LEFTOVER_DAYS, problem
    section = doc.get(SECTION)
    if section is None:
        return DEFAULT_LEFTOVER_DAYS, ""
    if not isinstance(section, dict):
        return DEFAULT_LEFTOVER_DAYS, f"{SECTION} 应是对象，实际是 {type(section).__name__}"
    raw = section.get(DAYS_KEY)
    if raw in (None, ""):
        return DEFAULT_LEFTOVER_DAYS, ""
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LEFTOVER_DAYS, f"{SECTION}.{DAYS_KEY} 不是整数：{raw!r}"
    low, high = DAYS_RANGE
    if not low <= days <= high:
        return DEFAULT_LEFTOVER_DAYS, f"{SECTION}.{DAYS_KEY} 越界（{low}-{high}）：{days}"
    return days, ""


def held(root, doc: dict, cfg) -> dict:
    """``{ok, at, problem, numbers, open_numbers, complete}`` from the label cache.

    ``numbers`` is the held set and ``open_numbers`` is every issue the cache
    lists. **Both are bare issue numbers and the file names no repository** —
    ``cache.write_issues`` keys ``labels.json`` by number alone — so neither may
    be attributed to a project here. The caller joins them to a repository
    through the ledger (:func:`super_agent.workbench_ui_overview.issue_repos`);
    using them as a global set is what rendered one project's held tickets on
    every project's page (QA cid 7382519374 P0-1).

    ``complete`` says whether that listing covered **every** open issue: the
    engine reads one page of 100, so on a busier repository an absent number may
    simply be past the page, and treating it as closed would drop a live ticket
    off this page.

    Absent or unreadable is ``ok=False`` with the reason, never an empty set: an
    empty set prints 「没有挂起单」, which is the opposite of 「不知道」.
    """
    directory = workbench_ui_config.runtime_dir(root, doc, cfg, cache_mod.CACHE_DIR)
    if directory is None:
        return {"ok": False, "at": "", "numbers": set(), "open_numbers": set(),
                "complete": False,
                "problem": f"找不到 {cache_mod.CACHE_DIR}/：标签缓存还没建立"}
    labels = cache_mod.read_labels(directory)
    if not labels:
        return {"ok": False, "at": cache_age(directory), "numbers": set(),
                "open_numbers": set(), "complete": False,
                "problem": f"{cache_mod.CACHE_DIR}/labels.json 读不出或为空"}
    numbers = {int(number) for number, items in labels.items()
               if any(str(item.get("name") or "") == HOLD_LABEL
                      for item in items if isinstance(item, dict))}
    return {"ok": True, "at": cache_age(directory), "numbers": numbers,
            "open_numbers": {int(number) for number in labels},
            "complete": listing_complete(directory), "problem": ""}


def listing_complete(directory: Path) -> bool:
    """Whether the cached listing covers every open issue.

    Two answers, and the second one exists because the flag was added later:

    * ``meta.json`` carries ``complete`` — what the writer measured;
    * a file without the flag is judged by its **count**: the engine asks for one
      page of :func:`super_agent.github.cache.list_page_size`, so a shorter
      listing is the last page and an absent issue really is closed, while a
      full one may be followed by more.

    Assuming completeness for a file nobody could check is what reported 15
    closed issues as leftovers (#178).
    """
    import json

    try:
        raw = json.loads((Path(directory) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    if "complete" in raw:
        return bool(raw.get("complete"))
    try:
        return int(raw.get("count") or 0) < cache_mod.list_page_size()
    except (TypeError, ValueError):
        return False





def threads(raw: dict, repo: str, cache: dict,
            index_doc: dict) -> tuple[dict[str, dict], list[int]]:
    """``(thread -> issues record, unattributed numbers)`` for one repository.

    Three sources. The ledger's ``issues`` table is the obvious one, and the
    other two exist because each covers a case it cannot:

    * **a held issue has no record.** The engine skips a ``stage:on-hold``
      issue entirely, so the most typical leftover — a held ticket nobody has
      started — never reaches ``issues``. The live deployment had seven of them
      (#170／179／180／181／182／189／193). A record synthesised from the label
      cache carries no title and no timestamps, which the page prints as 「—」
      rather than inventing activity.
    * **the label cache names no repository.** ``labels.json`` is keyed by bare
      number, so a number with no ledger record cannot be attributed on its own.
      :func:`super_agent.workbench_ui_overview.issue_repos` answers which
      repository each number belongs to; a number nobody can place is
      **unattributed** and returned apart, because printing it under this project
      is the cross-project leak QA measured (cid 7382519374 P0-1) and dropping it
      silently is the opposite failure.

    A number the ledger **does** place in another repository is dropped rather
    than reported as unattributed: 36 held, 36 owned by ``lwa``, is
    「不是这个项目的」, not 「不知道是哪个项目的」. ``repos(book)`` is what tells
    those two apart.
    """
    from . import workbench_index as index_mod
    from . import workbench_ui_overview as overview_mod

    owners = overview_mod.issue_repos(index_doc) or {}
    table, _problem = index_mod.table(raw, "issues")
    out = {}
    for key, rec in sorted((table or {}).items()):
        thread = index_mod.thread_of(key)
        if not thread or not isinstance(rec, dict):
            continue
        if thread.split("#")[0].lower() != repo.lower():
            continue
        out[thread] = rec
    unattributed: list[int] = []
    for number in sorted(cache.get("numbers") or set()):
        homes = owners.get(number) or set()
        if homes and repo.lower() not in homes:
            continue
        if not homes:
            unattributed.append(number)
            continue
        thread = f"{repo}#{number}"
        out.setdefault(thread, {"state": "", "title": "", "needs_person": []})
    return out, unattributed


def cache_age(directory: Path) -> str:
    """When the listing behind the label cache was fetched, local, or ``""``."""
    import json

    try:
        raw = json.loads((Path(directory) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return timefmt.epoch(raw.get("fetched_at") if isinstance(raw, dict) else None)


__all__ = ["DAYS_KEY", "DAYS_RANGE", "DEFAULT_LEFTOVER_DAYS", "HOLD_LABEL",
           "SECTION", "cache_age", "config_days", "held", "threads"]
