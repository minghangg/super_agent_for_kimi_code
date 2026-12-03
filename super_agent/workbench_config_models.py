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
from pathlib import Path

from . import model_profile_table as table_mod
from . import role_config
from .workbench_config_plan import NEXT_DISPATCH, plan, rel, rooted

#: Roles this page may write. ``worker`` is excluded on purpose: its model comes
#: from ``rotation`` (a list, not a profile), so a ``profiles.worker`` entry would
#: have no reader -- see the module docstring.
WRITABLE_ROLES = tuple(r for r in role_config.BUILTIN_ROLES if r != "worker")

#: The class every model edit belongs to. A profile is read when the next session
#: is dispatched; nothing in flight changes (the model is fixed at creation).
RESTART = NEXT_DISPATCH


def profiles_path(root, doc: dict) -> Path:
    """Where the profile table lives: two declared spellings, then the layout.

    ``engine.model_profiles_path`` then ``models.profiles_file`` — the order
    :mod:`super_agent.workbench_config_io` already copies, since an export and a
    save that resolved the key differently would disagree about which table is
    in force.
    """
    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                   or (doc.get("models") or {}).get("profiles_file") or "").strip()
    if not declared:
        return rooted(root, "config/model_profiles.json")
    path = Path(declared).expanduser()
    return path if path.is_absolute() else rooted(root, path)


def read(root, doc: dict) -> dict:
    """The table, or the reason it is not one. Never raises.

    ``exists`` and ``problem`` are separate on purpose (#182 r2): "there is no
    table yet" is the state of a fresh deployment and the first write creates
    it, while "the file is there and unreadable" is a defect that must not be
    answered by silently writing a new file over it.
    """
    path = profiles_path(root, doc)
    label = rel(root, path)
    if not path.is_file():
        return {"ok": True, "path": label, "exists": False, "problem": "",
                "table": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": label, "exists": True, "table": {},
                "problem": f"{label} 读不出：{type(exc).__name__}: {exc}"}
    if not isinstance(data, dict):
        return {"ok": False, "path": label, "exists": True, "table": {},
                "problem": f"{label} 顶层不是对象（实际 {type(data).__name__}）"}
    problem = table_mod.projects_problem(data.get("projects"))
    if problem:
        return {"ok": False, "path": label, "exists": True, "table": data,
                "problem": (f"{label} 的 {problem}：整张表按坏配置处理，"
                            "派单已回退内置默认")}
    return {"ok": True, "path": label, "exists": True, "problem": "", "table": data}


def effective(table: dict, role: str, project: str = "") -> dict:
    """One cell: the profile in force, and **which layer** answered it.

    The pick itself is :func:`super_agent.model_profile_table.pick` with
    ``lenient`` and ``quiet`` — one rule, not a second copy of "project, then
    global, then default". ``lenient`` is right here because a project the
    allowlist knows and the profile table has never seen is not a typo: it simply
    inherits, which is the fact this cell exists to show. ``quiet`` keeps a
    matrix of every (project, role) cell from printing one WARN per cell; the
    page prints the same fact as its 「内置默认」 column.
    """
    entry, source = table_mod.pick(table or {}, role, project, lenient=True,
                                   quiet=True)
    layer = {"project": "override", "role": "global", "config": "global"}.get(
        source, "builtin")
    return {"role": role, "project": project,
            "model": str(entry.get("model") or ""),
            "effort": str(entry.get("effort") or ""),
            "thinking": str(entry.get("thinking") or ""),
            "layer": layer}


def matrix(root, doc: dict, project_names=()) -> dict:
    """Every role's global value, and every (project, role) cell.

    ``project_names`` are the allowlist's projects; the table's own ``projects``
    keys are unioned in, so a project that has an override but no allowlist entry
    is still visible — hiding it would make the page disagree with the file it
    edits.
    """
    got = read(root, doc)
    table = got["table"]
    global_rows = [effective(table, role) for role in role_config.BUILTIN_ROLES
                   if role != "worker"]
    rotation = table.get("rotation")
    if not isinstance(rotation, list) or not rotation:
        from . import pick_worker_model
        rotation = list(pick_worker_model.ROTATION)
        rotation_source = "内置默认"
    else:
        rotation_source = "画像表"
    declared = set(table_mod.projects_of(table))
    names = sorted({str(n) for n in project_names if str(n).strip()} | declared)
    project_rows = []
    for name in names:
        for role in role_config.BUILTIN_ROLES:
            if role == "worker":
                continue
            cell = effective(table, role, name)
            cell["declared"] = name in declared
            project_rows.append(cell)
    return {"ok": got["ok"], "path": got["path"], "exists": got["exists"],
            "problem": got["problem"],
            "global_rows": global_rows,
            "rotation": [{"model": str(row.get("model") or ""),
                          "effort": str(row.get("effort") or "")}
                         for row in rotation if isinstance(row, dict)],
            "rotation_source": rotation_source,
            "project_names": names,
            "project_rows": project_rows,
            "note": ("覆盖（override）只改该项目的该角色；继承全局（global）跟着全局行走；"
                     "内置默认（builtin）是没人声明时的兜底。worker 的模型来自轮换，"
                     "轮换不分项目，本页只读。")}


def catalog_problem(model: str, effort: str) -> str:
    """Why this pair will not dispatch, or ``""`` when it is fine.

    A **warning**, not a refusal: the dispatcher is the real gate and refuses
    loudly (:mod:`super_agent.dispatch_profile`), while this page may simply be
    running on a machine whose kimi-code config cannot be read. Folding "cannot
    read the catalog" into "the model does not exist" would refuse a legitimate
    save, and refusing nothing while saying nothing would let a typo sit there
    quietly — so each case gets its own sentence.
    """
    try:
        from . import dispatch_cli

        catalog = dispatch_cli.load_catalog()
    except Exception as exc:                     # noqa: BLE001  reported, not raised
        return (f"拉不到 kimi-code 模型清单，未核对：{type(exc).__name__}: {exc}")
    if model not in catalog.aliases:
        return f"模型 {model!r} 不在 kimi-code 清单里：派单会拒绝这个角色"
    efforts = catalog.efforts_of(model)
    if efforts and effort not in efforts:
        return (f"模型 {model!r} 支持的 effort 是 {'/'.join(efforts)}，"
                f"不是 {effort!r}：派单会拒绝这个角色")
    return ""


def _spec(body: dict, current: dict) -> dict:
    """The entry after the edit: existing keys kept, the three in ``body`` set."""
    spec = dict(current)
    for key in ("model", "effort", "thinking"):
        if key in body and body[key] not in (None, ""):
            spec[key] = str(body[key]).strip()
    return spec


def allowlist_projects(root, doc: dict) -> list[str]:
    """The allowlist's project names, or ``[]`` when it cannot be read.

    A project that is *declared* in the profile table resolves under an explicit
    ``--project``; one that is not raises ``UnknownProject`` (#162 判据 5: a typo
    must not run silently on the global model). So a page that shows an
    「继承全局」 row for a project has to declare it, or the row would promise
    something the dispatcher refuses.
    """
    from . import workbench_config_projects as projects

    try:
        table = projects.read_project_table(root, doc)
    except (OSError, ValueError):
        return []
    return sorted(str(name) for name in (table.get("projects") or {}))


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
    if not got["ok"]:
        return plan(target=target, document={}, restart=RESTART,
                    code="profiles_unreadable", errors=[got["problem"]])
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
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="worker_not_a_profile",
                    errors=[("worker 的模型来自轮换（rotation），不是 profiles："
                             "写 profiles.worker 是没有调用方的死键。"
                             "轮换不分项目，改它请编辑画像表的 rotation 数组")])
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
        _declare(current, [*allowlist_projects(root, doc), project])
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
    problem = table_mod.projects_problem(current.get("projects"))
    if problem:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="invalid_table", errors=[problem])
    rotation = current.get("rotation")
    if not isinstance(rotation, list) or not rotation:
        return plan(target=target, document=got["table"], restart=RESTART,
                    code="rotation_missing",
                    errors=[(f"{target} 的 rotation 不是非空列表：整张表会被判坏配置，"
                             "先补齐再改角色")])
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
    if not got["ok"]:
        return plan(target=target, document={}, restart=RESTART,
                    code="profiles_unreadable", errors=[got["problem"]])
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


__all__ = ["RESTART", "WRITABLE_ROLES", "catalog_problem", "effective", "matrix",
           "model_project_clear", "model_update", "profiles_path", "read"]
