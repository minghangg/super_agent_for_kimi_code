"""The model-assignment table: read it, set one role, clear one override (#180).

Why this module exists
----------------------
#180 asks for one screen where a person sets a model per role **globally** and an
override per **(project, role)**. #162 already put the three layers in place
(:mod:`super_agent.model_profile_table`: project -> global -> built-in default),
so what was missing is a reader that shows all three at once and a writer that
edits the project layer. Both are one subject — "which model will a role run on,
here and there" — and neither belongs where the old write lived:
:mod:`super_agent.workbench_config_ops` is "one field on a document" with no
project dimension, and :mod:`super_agent.workbench_ui_config_view` is a page
reader. ``model_update`` therefore **moves here** rather than growing a second
copy (旧路径不再并存: the old refusal of ``project`` is gone).

Two rules the issue and its dependencies force, and where they are enforced:

* **No dead keys.** ``rotation`` is the worker's model source and it is *not*
  project-scoped (user ruling 2026-10-31, kept by #162's
  :func:`super_agent.model_profile_table.projects_problem`). So
  ``profiles.worker`` would be a key nothing reads, and
  ``projects.<p>.rotation`` is a config error. Both are refused with a sentence
  that names where workers are set instead. This is why #180's 判据 2 reads
  「worker」 but is delivered on a role: a project-level worker override cannot be
  expressed without contradicting that ruling.
* **An override and an inheritance are different facts.** Every cell reports
  ``override`` / ``global`` / ``builtin``; the page prints 「继承全局」 for the
  middle one instead of copying the value, because a copy cannot tell the
  operator whether changing the global row will move this project.

Nothing here writes a file. Both planners return the whole document after the
edit, and :mod:`super_agent.workbench_config_service` writes it through the one
transaction (preview -> diff -> confirm -> snapshot -> byte check -> rollback).
"""
from __future__ import annotations

import json

from . import model_profile_table as table_mod
from . import role_config
from .workbench_config_plan import NEXT_DISPATCH, plan, rel
from .workbench_config_table import (  # re-exported: the page imports one name
    catalog_problem,
    effective,
    matrix,
    profiles_path,
    read,
)

#: The class every model edit belongs to. A profile is read when the next session
#: is dispatched; nothing in flight changes (the model is fixed at creation).
RESTART = NEXT_DISPATCH


def _spec(body: dict, current: dict) -> dict:
    """The entry after the edit: existing keys kept, the three in ``body`` set."""
    spec = dict(current)
    for key in ("model", "effort", "thinking"):
        if key in body and body[key] not in (None, ""):
            spec[key] = str(body[key]).strip()
    return spec


def allowlist_projects(root, doc: dict) -> tuple[list[str], str]:
    """``(names, problem)``: the allowlist's projects, or why they are unknown.

    A project that is *declared* in the profile table resolves under an explicit
    ``--project``; one that is not raises ``UnknownProject`` (#162 判据 5: a typo
    must not run silently on the global model). So a page that shows an
    「继承全局」 row for a project has to declare it, or the row would promise
    something the dispatcher refuses.

    ``problem`` exists because the empty list was two different facts (QA r2
    P1-2): "this deployment has no projects" and "the table could not be read".
    Collapsing them meant a write that meant to declare *all* of them declared
    only the one named in the body — and every other project silently went from
    dispatching to ``UnknownProject``. The read side
    (:func:`super_agent.workbench_ui_config_models._project_names`) already
    returns the reason; this is the same answer on the write side.
    """
    from . import workbench_config_projects as projects

    try:
        table = projects.read_project_table(root, doc)
    except (OSError, ValueError) as exc:
        return [], f"项目表读不出，无法确定该声明哪些项目：{type(exc).__name__}: {exc}"
    return sorted(str(name) for name in (table.get("projects") or {})), ""


def _declare(current: dict, names) -> None:
    """Declare every name with an empty entry, which means 「inherit」.

    Empty rather than copied: an entry carrying the global value would be an
    override that happens to match today, and it would stop following the global
    row tomorrow.
    """
    layer = current.setdefault("projects", {})
    for name in names:
        layer.setdefault(str(name), {})


def _fresh() -> dict:
    """A table for a deployment that has none yet, with the built-in rotation."""
    from . import pick_worker_model

    return {"schema_version": 1, "rotation": json.loads(
        json.dumps(pick_worker_model.ROTATION)), "profiles": {}}


def model_update(root, doc: dict, body: dict) -> dict:
    """M3/M4: one role's model, globally or for one project.

    ``project`` is the only thing that decides the layer: without it the write
    lands in ``profiles.<role>``, with it in
    ``projects.<project>.profiles.<role>``. The old operation **refused**
    ``project`` (「模型分配没有项目维度，见 #162」); #162 landed, so that refusal is
    replaced here rather than kept beside this one.
    """
    path = profiles_path(root, doc)
    target = rel(root, path)
    got = read(root, doc)
    if got["exists"] and not got["accepted"]:
        # A table the dispatcher rejects is refused here too (QA P0 同根): saving
        # into it succeeds on disk and changes no dispatch, which is the one
        # outcome an operator cannot see. Repairing the file is a separate act.
        return plan(target=target, document={}, restart=RESTART,
                    code="table_rejected",
                    errors=[got["problem"], "先修文件，再改角色：本操作不写一张派单器不收的表"])
    role = str(body.get("role") or "").strip().lower()
    project = str(body.get("project") or "").strip()
    if not role:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="role_required", errors=["需要 role（要改哪个角色）"])
    if role not in role_config.BUILTIN_ROLES:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="role_unknown",
                    errors=[(f"角色只能是 {', '.join(role_config.BUILTIN_ROLES)}，"
                             f"实际 {role!r}")])
    if role == "worker":
        detail = ("worker 的模型来自轮换（rotation），不是 profiles："
                  "写 profiles.worker 是没有调用方的死键。"
                  "轮换不分项目，改它请编辑画像表的 rotation 数组"
                  "（网页操作为 model_rotation_update）")
        if project:
            detail += "；项目级 worker rotation 不支持（projects.<项目>.rotation 被拒）"
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="worker_not_a_profile", errors=[detail])
    current = json.loads(json.dumps(got["table"] or _fresh()))
    if project:
        entry = current.setdefault("projects", {}).setdefault(project, {})
        if not isinstance(entry, dict):
            return plan(target=target, document=got["table"], restart=RESTART,
                        code="project_shape",
                        errors=[f"projects[{project}] 不是对象，先修文件"])
        # Every allowlist project is declared here, not only ``project``: the page
        # shows them all as 「继承全局」, and a row that the dispatcher would
        # refuse (``UnknownProject``) would be a promise the page cannot keep.
        # A table that could not be read means that set is unknown, so writing
        # would *narrow* it (QA r2 P1-2) — refused rather than guessed.
        known, problem = allowlist_projects(root, doc)
        if problem:
            return plan(target=target, document=got["table"], restart=RESTART,
                        code="project_table_unreadable",
                        errors=[problem,
                                ("本操作写项目层时要把所有项目一起声明；读不出就会漏掉其它项目，"
                                 "它们会从可派单变成 UnknownProject。先修项目表")])
        _declare(current, [*known, project])
        profiles = entry.setdefault("profiles", {})
        # A table that gains a project layer is a schema 2 table. Writing the
        # layer into a file that still says 1 is a lie about its own shape.
        version = current.get("schema_version")
        current["schema_version"] = (2 if not isinstance(version, int) or version < 2
                                     else version)
    else:
        profiles = current.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="profiles_shape", errors=["profiles 不是对象，先修文件"])
    spec = _spec(body, profiles.get(role) or {})
    if not spec.get("model") or not spec.get("effort"):
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="profile_incomplete",
                    errors=[(f"{role} 的画像必须同时有 model 与 effort"
                             f"（改后会是 {spec}）")])
    profiles[role] = spec
    # The same gate ``load_profiles`` refuses on, applied to the document about to
    # be written: a save that produces a table the dispatcher discards is worse
    # than a refusal, because it reports success.
    problem = table_mod.table_problem(current)
    if problem:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="invalid_table",
                    errors=[f"改后这张表派单器仍会拒收：{problem}"])
    warnings = ["新派单起生效；在飞会话不改（模型在会话创建时确定）"]
    if project:
        warnings.append(f"只改项目 {project} 的 {role}：其它项目与全局画像不受影响")
        if project not in set(table_mod.projects_of(got["table"])):
            warnings.append(f"项目 {project} 首次登记进画像表："
                            f"`--profile {role} --project {project}` 从此可解析")
    trouble = catalog_problem(str(spec["model"]), str(spec["effort"]))
    if trouble:
        warnings.append(trouble)
    return plan(target=target, document=current, restart=RESTART, warnings=warnings,
                extra={"role": role, "project": project, "profile": spec})


def model_project_clear(root, doc: dict, body: dict) -> dict:
    """M5: delete one project's override, so the role inherits the global value.

    A separate operation rather than "model_update with an empty model": an empty
    model is an incomplete profile (refused), and deleting a key is a different
    intent from setting one. The warning names the value that takes over, because
    「继承」 is exactly what the operator cannot see from the deleted row.
    """
    path = profiles_path(root, doc)
    target = rel(root, path)
    got = read(root, doc)
    if got["exists"] and not got["accepted"]:
        # A table the dispatcher rejects is refused here too (QA P0 同根): saving
        # into it succeeds on disk and changes no dispatch, which is the one
        # outcome an operator cannot see. Repairing the file is a separate act.
        return plan(target=target, document={}, restart=RESTART,
                    code="table_rejected",
                    errors=[got["problem"], "先修文件，再改角色：本操作不写一张派单器不收的表"])
    role = str(body.get("role") or "").strip().lower()
    project = str(body.get("project") or "").strip()
    if not role or not project:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="arguments_missing",
                    errors=["需要 project 与 role（要清掉哪个项目的哪个角色）"])
    current = json.loads(json.dumps(got["table"] or {}))
    entry = (current.get("projects") or {}).get(project)
    profiles = (entry or {}).get("profiles") if isinstance(entry, dict) else None
    if not isinstance(profiles, dict) or role not in profiles:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="not_overridden",
                    errors=[(f"项目 {project} 没有角色 {role} 的覆盖："
                             "它已经继承全局，没有可清的东西")])
    del profiles[role]
    if not profiles:
        entry.pop("profiles", None)
    # The project stays **declared**: removing the entry would make
    # ``--project <p>`` raise ``UnknownProject``, i.e. clearing an override would
    # break the project's dispatch instead of returning it to the global row.
    inherited = effective(current, role, project)
    warnings = [(f"清掉后项目 {project} 的 {role} 继承 "
                 f"{inherited['model']}/{inherited['effort']}"
                 f"（{inherited['layer']}）；新派单起生效")]
    return plan(target=target, document=current, restart=RESTART, warnings=warnings,
                extra={"role": role, "project": project,
                       "inherited": inherited})


__all__ = ["RESTART", "catalog_problem", "effective", "matrix",
           "model_project_clear", "model_update", "profiles_path", "read"]
