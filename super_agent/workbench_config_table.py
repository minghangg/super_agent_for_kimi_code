"""The model-assignment **read** side: where the table is, and what it means (#180).

Why this module exists
----------------------
#180's screen asks one question per cell — 「这个角色现在跑什么模型」 — and the
answer has to come from the value the *dispatcher* will use, not from whatever
the file happens to say. So this module owns three things and nothing else:

* **where the table is** (:func:`profiles_path`) — the two declared spellings,
  then the layout default, which is the same chain
  ``pick_worker_model._profiles_path`` follows;
* **whether the dispatcher accepts it** (:func:`read`) — through
  :func:`super_agent.model_profile_table.table_problem`, the one gate
  ``load_profiles`` refuses on (QA P0: two shorter copies disagreed, and the page
  reported a model the dispatcher had already discarded);
* **which layer answers each cell** (:func:`effective`, :func:`matrix`) — the
  ``projects`` -> ``profiles`` -> built-in order, borrowed from
  :func:`super_agent.model_profile_table.pick` rather than re-implemented.

Split from :mod:`super_agent.workbench_config_models` when that file passed 300
logic lines with two subjects inside it: reading a table and editing one are
different jobs that fail in different directions (a read that lies, a write that
does not land). The writers stay there; they import from here.

Nothing here writes a file.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import model_profile_table as table_mod
from . import role_config
from .workbench_config_plan import rel, rooted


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
    """The table, or the reason the dispatcher will not use it. Never raises.

    ``exists``, ``problem`` and ``accepted`` are three different facts (#182 r2,
    #180 QA P0):

    * ``exists=False`` — a fresh deployment; the first write creates the table.
    * ``problem`` — the file is there and the dispatcher **rejects it whole**, so
      every role is on the built-in default whatever the file says. The sentence
      names the first fault, and comes from
      :func:`super_agent.model_profile_table.table_problem` — the same call
      ``pick_worker_model.load_profiles`` refuses on, so the page cannot promise a
      value the dispatcher has already thrown away.
    * ``accepted`` — the dispatcher will read this table for the next dispatch.

    ``table`` is returned even when rejected, because the *editor* needs the
    document it is about to repair; the **read** answer is ``problem``.
    """
    path = profiles_path(root, doc)
    label = rel(root, path)
    if not path.is_file():
        return {"ok": True, "path": label, "exists": False, "problem": "",
                "accepted": False, "table": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": label, "exists": True, "table": {},
                "accepted": False,
                "problem": f"{label} 读不出：{type(exc).__name__}: {exc}"}
    problem = table_mod.table_problem(data)
    if problem:
        return {"ok": False, "path": label, "exists": True, "table": data,
                "accepted": False,
                "problem": (f"{label} 的 {problem}：派单器**整表拒收**，"
                            "所有角色都在用内置默认，与本文件写的内容无关")}
    return {"ok": True, "path": label, "exists": True, "problem": "",
            "accepted": True, "table": data}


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

    **A rejected table answers with the built-in default, not with its own
    rows** (QA P0). This is the whole point of the section: 「这个角色现在跑什么
    模型」 is a question about what the *dispatcher* will do, so a table the
    dispatcher has thrown away must not be echoed back. ``rejected=True`` carries
    the reason, and :mod:`super_agent.workbench_ui_config_models` prints it above
    the rows so a cell never reads as a promise.
    """
    got = read(root, doc)
    rejected = got["exists"] and not got["accepted"]
    table = {} if rejected else got["table"]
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
    has_layer = table_mod.has_project_layer(table)
    names = sorted({str(n) for n in project_names if str(n).strip()} | declared)
    project_rows = []
    for name in names:
        for role in role_config.BUILTIN_ROLES:
            if role == "worker":
                continue
            cell = effective(table, role, name)
            cell["declared"] = name in declared
            if has_layer and not cell["declared"] and cell["layer"] != "override":
                # #162 判据 5: an **explicit** ``--project <p>`` must be declared
                # in the table or it raises ``UnknownProject``. So "this project
                # inherits" is true only for the key the dispatcher *infers* from
                # the session directory; for the flag the PM actually types, this
                # project does not resolve at all. Saying 「继承全局」 here was the
                # same "page says A, dispatcher does B" defect as the r1 P0, one
                # level down (QA r2 P1-1).
                #
                # The condition is **whether the project is declared**, not which
                # global layer answered: a role with no global profile falls to
                # ``builtin``, and that row fails on an explicit ``--project`` for
                # exactly the same reason.
                #
                # A table with **no** ``projects`` layer (schema v1) is the other
                # case (#3): there is no layer to be a member of, an explicit
                # ``--project`` falls back to the global profile with a WARN, so
                # the cell must not claim the dispatcher refuses it.
                cell["layer_note"] = "--project 会被拒（UnknownProject）：表里没登记这个项目"
                cell["inherits_from"] = cell["layer"]
                cell["layer"] = "undeclared"
            project_rows.append(cell)
    return {"ok": got["ok"], "path": got["path"], "exists": got["exists"],
            "problem": got["problem"], "accepted": got["accepted"],
            "rejected": rejected,
            "global_rows": global_rows,
            "rotation": [{"model": str(row.get("model") or ""),
                          "effort": str(row.get("effort") or "")}
                         for row in rotation if isinstance(row, dict)],
            "rotation_source": rotation_source,
            "project_names": names,
            "project_rows": project_rows,
            "note": ("覆盖（override）只改该项目的该角色；继承全局（global）跟着全局行走；"
                     "内置默认（builtin）是没人声明时的兜底。worker 的模型来自轮换；"
                     "全局轮换可用 model_rotation_update 修改，项目级轮换不支持。")}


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
