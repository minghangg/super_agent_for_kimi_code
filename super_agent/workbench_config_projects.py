"""The project table's write operations: D2 add, D4 remove, D3 update (#151).

Why this module exists
----------------------
The project table is the one write whose mistakes are **silent**: a wrong ``repo``
means the project receives no frames (#140's shape), and a removal cannot be
undone automatically. So its three operations carry more checks than the rest of
#151 put together, and they share a subject distinct from role/model edits: the
allowlist's schema, its overlay, and the second project source that 判据 12 makes
a refusal.

The rules encoded here, each from the issue:

* **``repo`` is immutable** (D3): changing a repository is removing one project
  and adding another. The refusal says so and names the two steps.
* **a removal deletes no data** (D4, 判据 6): it edits the table and warns about
  the frames that will stop arriving. The count comes from the engine's own
  ledger, and an unreadable ledger is reported as unknown rather than as zero.
* **two project sources disagreeing refuses the write** (判据 12, ruling A 甲):
  ``allowlist.json`` is the only project truth; ``gh_projects.json`` is the Issue
  channel. They may differ in membership, never about a repository.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import allowlist
from .workbench_config_plan import IMMEDIATE, plan, rel, rooted
from .workbench_config_project_fields import (
    as_ints as _as_ints,
    as_list as _as_list,
    credential_problem as _credential_problem,
    credential_warning as _credential_warning,
)
from .workbench_config_registry import project_problems

#: Fields D3 may change. ``repo`` is absent on purpose: changing a repository is
#: removing one project and adding another, and an edit that silently moves a
#: project's identity is how #140's "no frames arrive" happens.
EDITABLE_PROJECT_FIELDS = (
    "mode", "creation_mode", "cwd", "issues", "actions", "roles", "at_mode",
    "rules_root", "agent_runtime", "source", "credential", "model_profile")


def allowlist_path(root, doc: dict) -> Path:
    """Where the project table lives, by the same rule the page reads it with.

    Reusing :func:`super_agent.workbench_ui_config.allowlist_path` would make a
    page module a dependency of a writer; the rule itself is
    ``github.allowlist_file`` resolved against the root, which is two lines and
    is spelled once here for the write half.
    """
    from . import config_paths

    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    raw = config_paths.declared(github.get("allowlist_file"))
    if not raw:
        return rooted(root, "allowlist.json")
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else rooted(root, raw)


def read_project_table(root, doc: dict) -> dict:
    """The tracked table as JSON; ``{}`` when absent. Raises on unreadable bytes."""
    path = allowlist_path(root, doc)
    if not path.is_file():
        return {"schema_version": allowlist.SCHEMA_VERSION,
                "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                "projects": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TableShapeError(f"{path.name} 顶层应是 JSON 对象")
    return data


def precheck(root, doc: dict, *, env=None) -> dict | None:
    """The one gate every D-group write passes before it plans anything.

    Returns ``None`` when the write may proceed, else a finished refusal plan.
    It exists because the first version called :func:`project_problems` from
    ``project_add`` only: ``project_remove`` and ``project_update`` had no gate at
    all, and an operation that forgets the gate looks exactly like one that
    passes (QA P0-1). One entrance, three callers, so forgetting is not possible
    without deleting the call.

    The refusal is ``sources_disagree`` — the code 判据 12 names — and it is
    returned **before** the table is edited, so the bytes never move.
    """
    target = rel(root, allowlist_path(root, doc))
    try:
        table = read_project_table(root, doc)
    except (OSError, ValueError) as exc:
        return plan(target=target, document={}, restart=IMMEDIATE,
                    code="table_unreadable",
                    errors=[f"项目表读不出，未写入：{type(exc).__name__}: {exc}"])
    problems = project_problems(root, table, doc, env=env)
    if problems:
        return plan(target=target, document={}, restart=IMMEDIATE,
                    code="sources_disagree", errors=problems)
    return None


def project_add(root, doc: dict, body: dict) -> dict:
    """D2: append one project. Backing up and writing are the service's job."""
    target = rel(root, allowlist_path(root, doc))
    refused = precheck(root, doc)
    if refused is not None:
        return refused
    table = read_project_table(root, doc)
    projects = table.setdefault("projects", {})
    name = str(body.get("name") or "").strip()
    if not name:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="name_required", errors=["新增项目需要 name（项目短名）"])
    if name in projects:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="name_exists",
                    errors=[f"项目 {name!r} 已在 allowlist 里：改名或先移除"])
    entry = {"repo": str(body.get("repo") or "").strip(),
             "cwd": str(body.get("cwd") or "").strip() or ".",
             "mode": str(body.get("mode") or "observe"),
             "creation_mode": str(body.get("creation_mode") or "pm_created"),
             "issues": _as_ints(body.get("issues") or []),
             "actions": _as_list(body.get("actions") or list(allowlist.DEFAULT_ACTIONS)),
             "roles": _as_list(body.get("roles") or ["worker", "qa"]),
             "at_mode": bool(body.get("at_mode"))}
    for field in ("rules_root", "source", "credential", "model_profile",
                  "agent_runtime"):
        if field in body and body[field] not in (None, ""):
            entry[field] = body[field]
    pointer_error = _credential_problem(entry.get("credential"))
    if pointer_error:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="invalid_entry",
                    errors=[f"新增 {name!r}：{pointer_error}"])
    candidate = json.loads(json.dumps(table))
    candidate["projects"][name] = entry
    normalised, problem = _gate(candidate)
    if problem:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="invalid_entry",
                    errors=[f"新增 {name!r} 未通过 allowlist 校验：{problem}"])
    warnings = [f"新增后 {name} → {entry['repo']}，引擎**下一轮**即可见（无需重启）",
                _credential_hint(name)]
    if entry.get("credential"):
        warnings.append(_credential_warning(entry["credential"]))
        if body.get("_phase") == "apply" and body.get("confirm_credential_change") is not True:
            return plan(target=target, document=table, restart=IMMEDIATE,
                        code="confirm_credential_change_required",
                        errors=["新增项目带 credential 指针需显式 "
                                "confirm_credential_change=true"])
    if str(body.get("trash_root") or "").strip():
        warnings.append("回收站地址是全局配置（paths.trash_root），不属于单个项目："
                        "本字段被忽略，请到路径配置里改")
    return plan(target=target, document=normalised, restart=IMMEDIATE,
                warnings=warnings, extra={"project": name, "added": entry})


def _credential_hint(name: str) -> str:
    """#182 第 4 项：新建项目时告诉操作者这把钥匙从哪来。

    正文要求「新建项目配置时提示『该项目用哪个 GitHub 账户的密钥』，未配 ⇒ 落全局」。
    提示必须在**新建时**出现，而不只是事后在 A3 段查得到——事后查看是核对，
    不是引导。两句话都点出下一步做什么，不只陈述现状。
    """
    return (f"凭据：{name} 现在会**回落全局**（$GITHUB_TOKEN 或 auth/github.env）。"
            f"要让它用独立账户的 token，用配置中心的 project_credential_set 写入 "
            f"auth/projects/{name}.env")


def project_remove(root, doc: dict, body: dict, *, ledger: dict | None = None) -> dict:
    """D4: drop one project from the table. **Deletes no runtime data.**

    The warning is the point of this operation: an assignment whose thread names
    the removed repository keeps existing and stops receiving frames (#140's
    shape). ``ledger`` is the projection :func:`workbench_ui_projects.ledger`
    returns; when the caller has not read it, this reads it — one implementation
    of "which records belong to this repository", in the module that already owns
    the membership rule.
    """
    target = rel(root, allowlist_path(root, doc))
    refused = precheck(root, doc)
    if refused is not None:
        return refused
    table = read_project_table(root, doc)
    name = str(body.get("name") or "").strip()
    projects = table.get("projects") or {}
    entry = projects.get(name)
    if not isinstance(entry, dict):
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="project_unknown",
                    errors=[f"allowlist 里没有项目 {name!r}；现有："
                            + ("、".join(sorted(projects)) or "（无）")])
    if ledger is None:
        ledger = _ledger(root, doc)
    in_flight, issues = _impact(ledger, str(entry.get("repo") or ""))
    if ledger.get("ok"):
        cost = (f"移除后该项目的 {in_flight} 张非终态 assignment、{issues} 张在飞 issue "
                "**收不到帧**")
    else:
        cost = ("移除后该项目在飞的单会 **收不到帧**（台账读不出，"
                f"不能给出数量：{ledger.get('problem') or '未知原因'}）")
    warnings = [
        f"移除 {name} 只改 allowlist，不删除任何数据：data/ 下该项目的 assignment 仍在",
        cost + "，且无法自动恢复（要恢复只能重新新增）",
    ]
    candidate = json.loads(json.dumps(table))
    del candidate["projects"][name]
    normalised, problem = _gate(candidate)
    if problem:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="invalid_table",
                    errors=[f"移除后 allowlist 校验未过（未写入）：{problem}"])
    return plan(target=target, document=normalised, restart=IMMEDIATE,
                warnings=warnings,
                extra={"removed": name, "in_flight": in_flight, "issues": issues,
                       "entry": entry})


def project_update(root, doc: dict, body: dict) -> dict:
    """D3: change ``mode``/``creation_mode``/``cwd`` only. ``repo`` is refused.

    Refusing ``repo`` is a decision from the issue (「改 repo 等于换项目」): the
    error says so and names the two-step alternative, because an operator who
    typed the wrong repository needs to know what to do next, not just "no".
    """
    target = rel(root, allowlist_path(root, doc))
    refused = precheck(root, doc)
    if refused is not None:
        return refused
    table = read_project_table(root, doc)
    name = str(body.get("name") or "").strip()
    entry = (table.get("projects") or {}).get(name)
    if not isinstance(entry, dict):
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="project_unknown", errors=[f"allowlist 里没有项目 {name!r}"])
    if "repo" in body:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="repo_immutable",
                    errors=[(f"不允许改 repo（{entry.get('repo')} → {body['repo']}）："
                             "改 repo 等于换项目，请移除后新增")])
    candidate = json.loads(json.dumps(table))
    changed = {}
    credential_changed = False
    for field in EDITABLE_PROJECT_FIELDS:
        if field not in body:
            continue
        value = body[field]
        if field == "issues":
            value = _as_ints(value)
        elif field in ("actions", "roles"):
            value = _as_list(value)
        elif field == "at_mode":
            value = bool(value)
        if field == "credential":
            if value in (None, ""):
                if "credential" in candidate["projects"][name]:
                    candidate["projects"][name].pop("credential", None)
                    changed[field] = ""
                    credential_changed = True
                continue
            problem = _credential_problem(value)
            if problem:
                return plan(target=target, document=table, restart=IMMEDIATE,
                            code="invalid_entry", errors=[problem])
        if value != candidate["projects"][name].get(field):
            candidate["projects"][name][field] = value
            changed[field] = value
            if field == "credential":
                credential_changed = True
    if not changed:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="no_change",
                    errors=["没有可改的字段（允许的："
                            + "、".join(EDITABLE_PROJECT_FIELDS) + "）"])
    normalised, problem = _gate(candidate)
    if problem:
        return plan(target=target, document=table, restart=IMMEDIATE,
                    code="invalid_entry",
                    errors=[f"{name} 改后未通过 allowlist 校验：{problem}"])
    warnings = []
    if credential_changed:
        warnings.append(_credential_warning(changed.get("credential") or "（清除）"))
        if body.get("_phase") == "apply" and body.get("confirm_credential_change") is not True:
            return plan(target=target, document=table, restart=IMMEDIATE,
                        code="confirm_credential_change_required", errors=warnings)
    return plan(target=target, document=normalised, restart=IMMEDIATE,
                warnings=warnings, extra={"project": name, "changed": changed})


def _gate(candidate: dict) -> tuple[dict, str]:
    from . import workbench_config_write as writer

    return writer.validate_allowlist(candidate)


def _ledger(root, doc: dict) -> dict:
    """The assignment ledger projection for ``root``. Never raises.

    Delegates to :func:`super_agent.workbench_ui_projects.ledger`, where the
    membership rule (an assignment's thread, not its issue number) already lives:
    a second implementation here would be the "two answers" failure.
    """
    from . import workbench_ui_projects

    try:
        return workbench_ui_projects.ledger(
            root, doc, rooted(root, "config/agent.json"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "code": "ledger_unreadable", "records": [],
                "problem": f"台账读不出：{type(exc).__name__}: {exc}"}


def _impact(ledger: dict, repo: str) -> tuple[int, int]:
    """``(non-terminal assignments, distinct issues)`` for ``repo``.

    Reads the projection :func:`super_agent.workbench_ui_projects.ledger`
    returns, not the raw file: membership is the thread's repository half, and
    that rule already lives there.
    """
    if not ledger.get("ok"):
        return 0, 0
    from . import assignments, issuekey

    repo = issuekey.repo_full(repo)
    rows = [rec for rec in ledger.get("records") or []
            if issuekey.split_key(rec.get("thread"))[0] == repo]
    from .engine_parts import closeout

    active = [rec for rec in rows
              if closeout.open_now(rec, assignments.ACTIVE_STATES)]
    issues = {rec.get("issue") for rec in active if rec.get("issue") is not None}
    return len(active), len(issues)


__all__ = ["EDITABLE_PROJECT_FIELDS", "TableShapeError", "allowlist_path", "precheck",
           "project_add", "project_remove", "project_update", "read_project_table"]
