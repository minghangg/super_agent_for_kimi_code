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
    """``{ok, at, problem, numbers, open_numbers, complete, repo}`` from the cache.

    ``numbers`` is the held set and ``open_numbers`` is every issue the cache
    lists. Both are bare issue numbers — ``labels.json`` is keyed by number
    alone — so **``repo`` is what makes them attributable at all**: it is the
    repository the listing was read from, written into ``meta.json`` by
    :func:`super_agent.github.cache.write_issues` (#178 QA 7383222403 P0-2).

    ``repo == ""`` means the snapshot predates that field. The caller then has
    to decide, and the honest answer differs from the ledger join: a single-project
    page may claim the numbers when *its* repository is the only one the
    deployment polls, because the cache could not have come from anywhere else
    (:func:`super_agent.workbench_ui_project_extra.threads`).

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
                "complete": False, "repo": "",
                "problem": f"找不到 {cache_mod.CACHE_DIR}/：标签缓存还没建立"}
    labels = cache_mod.read_labels(directory)
    if not labels:
        return {"ok": False, "at": cache_age(directory), "numbers": set(),
                "open_numbers": set(), "complete": False, "repo": "",
                "problem": f"{cache_mod.CACHE_DIR}/labels.json 读不出或为空"}
    numbers = {int(number) for number, items in labels.items()
               if any(str(item.get("name") or "") == HOLD_LABEL
                      for item in items if isinstance(item, dict))}
    return {"ok": True, "at": cache_age(directory), "numbers": numbers,
            "open_numbers": {int(number) for number in labels},
            "complete": listing_complete(directory),
            "repo": source_repo(directory), "problem": ""}


def source_repo(directory: Path) -> str:
    """The repository the cached listing came from, or ``""`` when not recorded.

    ``""`` is not 「unknown repository, assume any」 — it is 「this snapshot
    cannot say」, and the caller must fall back to evidence that can (the ledger,
    or a deployment that polls exactly one repository).
    """
    import json

    try:
        raw = json.loads((Path(directory) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("repo") or "")


def listing_complete(directory: Path) -> bool:
    """Whether the cached listing covers every open issue.

    Two answers, and the second one exists because the flag was added later:

    * ``meta.json`` carries ``complete`` — what the writer measured;
    * a file without the flag is judged by its **page size**: the engine asks
      for one page of :func:`super_agent.github.cache.list_page_size`, so a
      shorter listing is the last page and an absent issue really is closed,
      while a full one may be followed by more.

    The count it compares is ``page``, not ``count``: ``ids.json``'s ``count``
    holds the **rows** the engine kept (open, non-held), and a deployment with
    held tickets would look incomplete on every read. Snapshots written before
    ``page`` existed fall back to ``count``, and to ``labels.json``'s own size
    when neither is usable — three answers because this file's fields changed
    meaning once, and a reader must not inherit the old meaning silently.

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
    if "complete" in raw and not raw.get("complete"):
        return False
    page = _page_size(raw, directory)
    if page is None:
        return False
    return page < cache_mod.list_page_size()


def _page_size(raw: dict, directory: Path) -> int | None:
    """How many issues the cached page carried, or ``None`` when nothing says."""
    for key in ("page", "count"):
        try:
            value = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value:
            return value
    try:
        labels = cache_mod.read_labels(Path(directory))
    except (OSError, ValueError):
        return None
    return len(labels) or None





def threads(raw: dict, repo: str, cache: dict,
            index_doc: dict) -> tuple[dict[str, dict], list[int]]:
    """``(thread -> issues record, unattributed numbers)`` for one repository.

    Two sources, and neither may veto the other.

    * **The ledger's ``issues`` table** is the obvious one, and it is joined to
      this repository by the thread's own ``owner/repo`` half.
    * **The label cache** supplies the tickets the ledger never saw, and their
      **source repository decides whose they are** (``cache["repo"]``, written
      into ``meta.json`` by the engine that did the reading). A held issue is
      never triaged — the engine skips ``stage:on-hold`` entirely — so the
      ledger cannot place exactly the tickets this feature exists for. Treating
      「台账没有记录」 as 「无法归属」 deleted seven of the live deployment's
      eleven held tickets from their own project's page (QA 7383222403 P0-1).

    Attaching a cache number to a repository, in order:

    1. the ledger names it — use that, and drop it when it names **another**
       repository (the one case that is genuinely 「不是这个项目的」);
    2. otherwise ``cache["repo"]`` names the reader's repository — the cache
       came from it, so the number belongs to it, and to it alone. Two
       repositories that both use 「#3」 are told apart by this and nothing else
       (QA 7383222403 P0-2);
    3. otherwise — an older snapshot with no ``repo``, or a ledger that cannot
       read — the number is **unattributed**. A deployment that polls exactly
       one repository never reaches here: :func:`polled_repo` answers for it.

    A synthesised record carries no title and no timestamps, which the page
    prints as 「—」 rather than inventing activity.
    """
    from . import workbench_index as index_mod
    from . import workbench_ui_issue_map as issue_map_mod

    owners = issue_map_mod.from_document(index_doc) or {}
    source = str(cache.get("repo") or "").strip().lower()
    if not source:
        source = str(cache.get("repo") or cache.get("polled") or "").strip().lower()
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
        if not homes and source and source != repo.lower():
            continue
        if not homes and not source:
            unattributed.append(number)
            continue
        thread = f"{repo}#{number}"
        out.setdefault(thread, {"state": "", "title": "", "needs_person": []})
    return out, unattributed


def polled_repo(root, listed: dict | None = None) -> str:
    """The one repository this deployment's engine polls, or ``""``.

    ``engine.json`` is the file the engine's own source factory reads, and it
    declares exactly one ``github.repo``. That is why the label cache is global:
    there is only one repository behind it, so a snapshot that does not name its
    origin can still be attributed to the only repository that could have
    written it (#178 QA 7383222403 P1-1).

    ``listed`` is the allowlist answer, consulted when ``engine.json`` is absent:
    a deployment whose project table names exactly one repository is in the same
    position. Several projects answer ``""`` — a page must not guess which of
    them wrote the cache, and the caller then reports the numbers as
    unattributable.
    """
    import json

    for candidate in (Path(root) / "engine.json",
                      Path(root) / "config" / "engine.json"):
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            repo = str((raw.get("github") or {}).get("repo") or "").strip()
            if repo:
                return repo.lower()
    repos = {str(row.get("repo") or "").strip().lower()
             for row in ((listed or {}).get("rows") or []) if row.get("repo")}
    repos.discard("")
    return repos.pop() if len(repos) == 1 else ""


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
