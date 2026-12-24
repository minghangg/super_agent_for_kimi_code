"""The one table that says which pages and JSON endpoints this service answers.

Adding one page used to be five edits in three files: the nav's anchors and its
format-argument list in :mod:`super_agent.workbench_ui_page`, ``PAGES`` and
``ROUTES`` in ``serve``, and a branch in ``_render``. The argument list was the
easy one to miss, and missing it raised ``KeyError`` at render time.

So this table is the only list: **a new page is one row.**

**Exact matches only.** The two pattern routes -- ``/projects/<项目短名>`` and
``/api/backups/<包名>/verify.json`` -- stay in ``serve.py`` and reach the 404
list through :func:`routes`. Do not grow a pattern matcher here: a second
dispatcher beside the handler is the "two answers" failure the charters refuse,
and the handler's shape-check-then-lookup is part of the read-only guarantee.

**No page module is imported here at import time.** ``view``/``render`` are
``"module:function"`` strings resolved by :func:`resolve` on first use, so this
module cannot join an import cycle with the modules whose rows it holds.
"""
from __future__ import annotations

import importlib
from typing import NamedTuple


class Entry(NamedTuple):
    """One row: ``path`` is ``None`` for an API with no page; an empty ``title``
    keeps it out of the nav. ``view`` is ``(insp) -> dict``, ``render`` is
    ``(view) -> str``, both ``"module:function"`` specs.

    ``query`` says the view takes the request's query string as a **second**
    argument (``(insp, query) -> dict``). It is a row property rather than a
    per-page branch in ``serve``: the handler passes the query to every row and
    each row decides, so a page that reads ``?issue=81`` does not need a
    special case added to the dispatcher (#152).
    """

    path: str | None
    name: str
    title: str
    api: str | None
    view: str
    render: str | None
    query: bool = False


#: Every page and endpoint. **Adding a page is adding one row here.**
ENTRIES = (
    Entry(None, "inspect", "", "/api/inspect.json",
          "workbench_ui_view:inspect_json", None),
    Entry("/", "home", "需要我", "/api/home.json",
          "workbench_ui_home:home", "workbench_ui_home_page:render_home"),
    Entry("/overview", "overview", "总体概览", "/api/global.json",
          "workbench_ui_overview:overview",
          "workbench_ui_overview_page:render_overview"),
    Entry("/deployment", "deployment", "部署", "/api/overview.json",
          "workbench_ui_view:overview", "workbench_ui_page:render_overview"),
    Entry("/projects", "projects", "项目", "/api/projects.json",
          "workbench_ui_projects:projects",
          "workbench_ui_projects_page:render_projects"),
    Entry("/questions", "questions", "AT 问卷", "/api/questions.json",
          "workbench_ui_question_page:list_view",
          "workbench_ui_question_page:render_list", True),
    Entry(None, "project-groups", "", "/api/project-groups.json",
          "workbench_ui_project_extra:api_detail", None, True),
    Entry("/config", "config", "配置（脱敏）", "/api/config.json",
          "workbench_ui_view:config_table", "workbench_ui_page:render_config"),
    Entry("/config/write", "config-write", "配置写操作", "/api/config/write.json",
          "workbench_ui_config_page:view",
          "workbench_ui_config_page:render"),
    Entry("/config/credentials", "config-credentials", "项目凭据",
          "/api/config/credentials.json",
          "workbench_ui_config_credentials_page:view",
          "workbench_ui_config_credentials_page:render"),
    Entry("/migration", "migration", "迁移任务", "/api/migration.json",
          "workbench_ui_migration_page:view",
          "workbench_ui_migration_page:render", True),
    Entry("/backups", "backups", "备份／归档", "/api/backups.json",
          "workbench_ui_view:backups", "workbench_ui_page:render_backups"),
    Entry("/health", "health", "健康", "/api/health.json",
          "workbench_ui_health:health_view",
          "workbench_ui_health_page:render_health"),
    Entry("/timeline", "timeline", "时间线", "/api/timeline.json",
          "workbench_ui_timeline:timeline_view",
          "workbench_ui_timeline_page:render_timeline", True),
    Entry("/backlog", "backlog", "积压", "/api/backlog.json",
          "workbench_ui_timeline:backlog",
          "workbench_ui_backlog_page:render_backlog"),
    Entry("/search", "search", "搜索", "/api/search.json",
          "workbench_ui_search:search_view",
          "workbench_ui_search_page:render_search", True),
    Entry("/events", "events", "事件流", "/api/events.json",
          "workbench_ui_events:events_view",
          "workbench_ui_events_page:render_events", True),
    Entry("/audit", "audit", "操作审计", "/api/audit.json",
          "workbench_ui_audit:audit_view",
          "workbench_ui_audit_page:render_audit"),
)


def pages() -> dict[str, str]:
    """``path -> name`` for the rows that are pages; the handler's page gate."""
    return {row.path: row.name for row in ENTRIES if row.path}


def jsons() -> frozenset[str]:
    """Every JSON path the service answers."""
    return frozenset(row.api for row in ENTRIES if row.api)


def nav() -> list[tuple[str, str, str]]:
    """``(path, title, name)`` in nav order; no title means not a nav item."""
    return [(row.path, row.title, row.name) for row in ENTRIES
            if row.path and row.title]


def routes(*, patterns: dict[str, str] | None = None,
           tail: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Exact-match routes in table order: pages with their patterns, then APIs.

    ``patterns`` places a pattern route beside the page it belongs to; ``tail``
    holds the patterns with no page. Both are passed in by ``serve``, which owns
    them. The 404 body's contract is the **set** ("same paths, none dropped");
    the order follows the table, because a second ordering field would be a
    second answer to what exists.
    """
    beside = patterns or {}
    out = [sub for row in ENTRIES if row.path
           for sub in (row.path, beside.get(row.path)) if sub]
    return tuple(out + [row.api for row in ENTRIES if row.api] + list(tail))


def find(field: str, value: str) -> Entry | None:
    """The row whose ``field`` equals ``value``, or ``None``. No default row.

    Asked per request rather than answered from a snapshot: a row registered
    after import must reach the handler, or the gate and the 404 page disagree.
    """
    return next((row for row in ENTRIES
                 if getattr(row, field) is not None and getattr(row, field) == value),
                None)


_CACHE: dict[str, object] = {}


def resolve(spec: str):
    """``"module:function"`` -> callable, imported once and cached."""
    if spec not in _CACHE:
        module_name, _, attr = spec.partition(":")
        if not module_name or not attr:
            raise ValueError(f"注册表条目必须是 '模块:函数'，实际 {spec!r}")
        module = importlib.import_module(f".{module_name}", __package__)
        target = getattr(module, attr, None)
        if not callable(target):
            raise TypeError(f"{spec} 不是可调用对象（实际 {target!r}）")
        _CACHE[spec] = target
    return _CACHE[spec]


def render_page(name: str, insp: dict, query: str = "") -> str:
    """Compose one page: ``render(view(insp[, query]))``, both resolved lazily.

    ``query`` is the raw query string. A row that declares ``query=True`` gets
    it as the second argument; every other row keeps the one-argument form, so
    adding a page that reads ``?issue=81`` is still one row and no branch in the
    handler (#152).
    """
    row = find("name", name)
    if row is None or row.render is None:
        raise KeyError(f"没有注册这个页面（或它只有 API）：{name!r}")
    view = resolve(row.view)
    return resolve(row.render)(view(insp, query) if row.query else view(insp))


def payload(path: str, insp: dict, query: str = "") -> dict:
    """One JSON body: the row's view function applied to the inspection."""
    row = find("api", path)
    if row is None:
        raise KeyError(f"没有注册的 API：{path!r}")
    view = resolve(row.view)
    return view(insp, query) if row.query else view(insp)


__all__ = ["ENTRIES", "Entry", "find", "jsons", "nav", "pages", "payload",
           "render_page", "resolve", "routes"]
