"""``gh_projects_update``: maintain the Issue-channel registration separately."""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_config_plan import IMMEDIATE, plan, rel


def _repo_ok(repo: str) -> bool:
    return isinstance(repo, str) and repo.count("/") == 1 and \
        all(part.strip() for part in repo.split("/"))


def _load(path: Path) -> tuple[dict, str]:
    if not path.is_file():
        return {"schema_version": 1, "projects": {}}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{path.name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, f"{path.name} 顶层不是对象"
    return data, ""


def _effective_allowlist(root, doc) -> tuple[dict, str]:
    from . import allowlist
    from . import workbench_config_projects as projects

    try:
        tracked = projects.read_project_table(root, doc)
    except (OSError, ValueError) as exc:
        return {}, f"项目表读不出：{type(exc).__name__}: {exc}"
    overlay = {}
    local = allowlist.overlay_path(projects.allowlist_path(root, doc))
    if local.is_file():
        try:
            raw = json.loads(local.read_text(encoding="utf-8"))
            overlay = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            overlay = {}
    try:
        return allowlist.validate(allowlist.merge_overlay(tracked, overlay)), ""
    except (ValueError, allowlist.AllowlistError) as exc:
        return {}, f"allowlist 校验未过：{exc}"


def _cross_conflicts(candidate: dict, allowlist_doc: dict, other_docs: list[dict]) -> list[str]:
    listed = (allowlist_doc.get("projects") or {}) if isinstance(allowlist_doc, dict) else {}
    mine = candidate.get("projects") if isinstance(candidate.get("projects"), dict) else {}
    problems = []
    for name, repo in sorted(mine.items()):
        entry = listed.get(name)
        if isinstance(entry, dict) and str(entry.get("repo") or "") and \
                str(repo).lower() != str(entry["repo"]).lower():
            problems.append(f"{name}：allowlist 写 {entry['repo']}，gh_projects 写 {repo}"
                            "（同名项目 repo 冲突，阻塞写入）")
        for index, other in enumerate(other_docs):
            rows = other.get("projects") if isinstance(other, dict) else None
            if isinstance(rows, dict) and name in rows and \
                    str(rows[name]).lower() != str(repo).lower():
                problems.append(f"{name}：另一个登记源（#{index + 1}）写 {rows[name]}，"
                                f"本次候选写 {repo}（同名 repo 冲突）")
    return problems


def gh_projects_update(root, doc: dict, body: dict) -> dict:
    """Set or remove one project's Issue-channel entry, with cross-source checks."""
    from . import workbench_config_members as members_mod
    from . import workbench_config_package_import as helper_mod
    from . import workbench_config_registry as registry

    path = helper_mod._gh_path(Path(root), doc)
    target = rel(root, path)
    current, problem = _load(path)
    if problem:
        return plan(target=target, document={}, restart=IMMEDIATE,
                    code="gh_unreadable", errors=[problem])
    allowed, allow_problem = _effective_allowlist(root, doc)
    if allow_problem:
        return plan(target=target, document=current, restart=IMMEDIATE,
                    code="table_unreadable", errors=[allow_problem])
    name = str(body.get("project") or body.get("name") or "").strip()
    if not name:
        return plan(target=target, document=current, restart=IMMEDIATE,
                    code="name_required", errors=["gh_projects_update 需要 project（项目短名）"])
    remove = bool(body.get("remove"))
    repo = str(body.get("repo") or "").strip()
    candidate = json.loads(json.dumps(current))
    projects = candidate.setdefault("projects", {})
    if not isinstance(projects, dict):
        return plan(target=target, document=current, restart=IMMEDIATE,
                    code="invalid_entry", errors=["gh_projects.projects 不是对象"])
    if remove:
        if name not in projects:
            return plan(target=target, document=current, restart=IMMEDIATE,
                        code="project_unknown",
                        errors=[f"gh_projects 没有登记 {name!r}；现有："
                                + ("、".join(sorted(projects)) or "（无）")])
        projects.pop(name)
    else:
        if not _repo_ok(repo):
            return plan(target=target, document=current, restart=IMMEDIATE,
                        code="invalid_entry",
                        errors=[f"{name!r}: repo 必须是 owner/repo，实际 {repo!r}"])
        projects[name] = repo
    checked = members_mod.validate_config_member("gh_projects", candidate)
    if not checked["ok"]:
        return plan(target=target, document=current, restart=IMMEDIATE,
                    code="invalid_entry", errors=list(checked["errors"]))
    other_docs = []
    for extra in registry.registration_paths(root, doc):
        try:
            if extra.resolve() == path.resolve():
                continue
        except OSError:
            continue
        data, _err = _load(extra)
        if data:
            other_docs.append(data)
    conflicts = _cross_conflicts(candidate, allowed, other_docs)
    if conflicts:
        return plan(target=target, document=current, restart=IMMEDIATE,
                    code="sources_disagree", errors=conflicts)
    warnings = [f"gh_projects：{name} → {repo if not remove else '（移除）'}；"
                "引擎下一轮读取登记表"]
    return plan(target=target, document=candidate, restart=IMMEDIATE,
                warnings=warnings,
                extra={"project": name, "repo": "" if remove else repo,
                       "removed": remove})


__all__ = ["gh_projects_update"]
