"""Joining the allowlist key to the GitHub project table's name (#185 r4).

Why a module
------------
The two tables use **different names for the same project**: ``allowlist.json``
keys the deployment's own short name, and ``gh_projects.json`` keys the name
``issue_cli`` resolves ``--project`` against. ``pm_dispatch`` handed one to the
other and every real ``--post-comment`` failed with ``未知项目`` (SR 7339285191).

The join is the ``repo`` both entries carry -- never a name in code (#166 hard
constraint 2). This module is one read-only question with four answers: the full
name, an unreadable table, a repo that matches nothing, and a repo that matches
two keys. The last two are refusals, not guesses: picking one would make two
issues' comments land on one project, and the reader would not know.
"""
from __future__ import annotations

import json
from pathlib import Path

from super_agent import agent_config


def github_project_name(table, project: str) -> tuple[str, str]:
    """``(full_name, problem)`` -- the project's key in the GitHub project table.

    The allowlist and the GitHub table are **two different name spaces**, and
    ``pm_dispatch`` was handing one to the other (SR 7339285191: ``--post-comment``
    failed with ``未知项目`` because the allowlist key went to
    ``issue_cli``, which only knows the full name).

    The join is the ``repo`` they share, never a name in code (hard constraint
    2): the allowlist entry says ``owner/repo``, and the table entry whose value
    is that same ``owner/repo`` is the name ``issue_cli`` accepts. ``problem`` is
    the third answer -- an unreadable table must not read as "no such project",
    and two keys sharing one repo must not silently pick one.
    """
    repo = str((table.project(project) or {}).get("repo") or "").strip().lower()
    if not repo:
        return "", (f"项目 {project!r} 在 allowlist 里没有 repo，无法映射到 GitHub 项目表")
    names, problem = _repo_index()
    if problem:
        return "", problem
    hits = sorted(name for name, value in names.items() if value == repo)
    if not hits:
        return "", (f"GitHub 项目表里没有 repo={repo} 的条目（allowlist 键 {project!r}）。"
                    f"两张表要能对上：项目表的 value 必须是同一个 owner/repo")
    if len(hits) > 1:
        return "", (f"repo={repo} 在 GitHub 项目表里对应多个键：{'/'.join(hits)}；"
                    f"不替你选，请修其中一张表")
    return hits[0], ""


def _repo_index() -> tuple[dict, str]:
    """``{full_name: repo_lower}`` from the GitHub project table, or a problem."""
    table = agent_config.projects()
    if table:
        return {str(k).lower(): str(v).strip().lower() for k, v in table.items()}, ""
    raw = agent_config.projects_file()
    if not raw:
        return {}, ("没有 GitHub 项目表：既没有内联 projects，也没有配置 "
                    "paths.projects_file，无法把 allowlist 键映射成项目全名")
    path = Path(raw)
    if not path.is_file():
        return {}, f"GitHub 项目表不存在：{path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"GitHub 项目表读不出：{path}（{type(exc).__name__}: {exc}）"
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return {}, f"GitHub 项目表格式不对：{path} 需要 {{\"projects\": {{...}}}}"
    return {str(k).lower(): str(v).strip().lower() for k, v in projects.items()}, ""


