"""The model-assignment section of the configuration page: three layers, one screen (#180).

Why this module exists
----------------------
#180 asks the page to answer two questions side by side: 「每个角色现在跑什么模型」
and 「每个项目的这个角色覆盖了没有」. The answer is
:func:`super_agent.workbench_config_models.matrix` — one computation, shared with
nothing else — and this module only escapes it. It lives beside
:mod:`super_agent.workbench_ui_config_layers` for the same reason that one does:
#179 pushed :mod:`super_agent.workbench_ui_config_page` past the 300-logic-line
target, and a section is the unit that file splits by.

Two rendering rules:

* **「继承全局」 is printed as words, not as the inherited value.** Copying the
  value into the cell would look identical to an override and would hide the one
  fact the operator needs: whether changing the global row moves this project.
* **The dropdowns come from one catalog.** :func:`super_agent.workbench_config_models.catalog_problem`
  and this module both read ``dispatch_cli.load_catalog()`` — the reader the
  dispatcher validates against — so the page cannot offer a model the dispatcher
  would refuse. A catalog that cannot be read prints its reason and the fields
  fall back to free text; it never renders an empty dropdown that reads as "you
  have no models" (#148).

Nothing here writes and nothing here decides a layer.
"""
from __future__ import annotations

import html

from . import workbench_config_models as models
from .workbench_ui_page import kv, table, warnings

#: The three layers as the words the page prints. ``builtin`` is the only one
#: that is not a row in the file, which is why it says so.
LAYER_WORDS = {
    "override": "项目覆盖",
    "global": "继承全局",
    "builtin": "内置默认",
}


def choices(catalog=None) -> dict:
    """``{"model": [...], "effort": [...]}`` from the kimi-code catalog, or ``{}``.

    Flattened across providers because the form posts one value; the provider is
    implicit in the alias, which is what ``--model`` takes. An unreadable catalog
    answers ``{}`` — the caller prints the reason and renders plain inputs.
    """
    if catalog is None:
        try:
            from . import dispatch_cli

            catalog = dispatch_cli.load_catalog()
        except Exception:                          # noqa: BLE001  reported by view()
            return {}
    try:
        aliases = list(catalog.aliases)
        efforts: list[str] = []
        for alias in aliases:
            for effort in catalog.efforts_of(alias):
                if effort not in efforts:
                    efforts.append(effort)
    except (AttributeError, TypeError):
        return {}
    return {"model": aliases, "effort": efforts}


def view(doc: dict, root, catalog=None) -> dict:
    """The matrix, the rotation, the dropdown choices and any catalog problem."""
    names, problem = _project_names(root, doc)
    got = models.matrix(root, doc, names)
    got["catalog_problem"] = problem
    got["choices"] = choices(catalog)
    return got


def _project_names(root, doc: dict) -> tuple[list[str], str]:
    """The allowlist's project names, or ``([], reason)``.

    Read through the write half's reader rather than the page's, because the
    matrix has to show the projects this page can write overrides for; a project
    visible only in ``model_profiles.json`` is unioned in by
    :func:`super_agent.workbench_config_models.matrix` itself.
    """
    from . import workbench_config_projects as projects

    try:
        table_doc = projects.read_project_table(root, doc)
    except (OSError, ValueError) as exc:
        return [], f"项目表读不出，项目列可能不全：{type(exc).__name__}: {exc}"
    return [str(name) for name in (table_doc.get("projects") or {})], ""


def render(data: dict) -> str:
    """全局角色表、worker 轮换、每项目覆盖表，然后是可写操作的说明。"""
    body = ["<h2>模型分配（全局角色 ＋ 项目×角色）</h2>"]
    body.append(kv([("画像表", data.get("path") or "（未配置）"),
                    ("文件状态", "存在" if data.get("exists") else "不存在（首次保存会创建）")]))
    if data.get("problem"):
        body.append(warnings([data["problem"]], level="模型表"))
    if data.get("catalog_problem"):
        body.append(warnings([data["catalog_problem"]], level="模型清单"))
    rows = [[html.escape(row["role"]), html.escape(row["model"]),
             html.escape(row["effort"]),
             html.escape(LAYER_WORDS.get(row["layer"], row["layer"]))]
            for row in data.get("global_rows") or []]
    body.append(table(["角色", "model", "effort", "层"], rows,
                      caption="全局角色模型（改这里影响所有项目）",
                      empty="没有角色（配置读不出）"))
    rotation = [[html.escape(row.get("model") or ""), html.escape(row.get("effort") or "")]
                for row in data.get("rotation") or []]
    body.append(table(["model", "effort"], rotation,
                      caption=f"worker 轮换（来源：{data.get('rotation_source') or '—'}）",
                      empty="没有轮换档位"))
    body.append('<p class="hint">worker 的模型来自轮换而不是角色画像：轮换在会话之间平摊'
                '同一模型的日额度，<strong>按项目拆开会破坏这个目的</strong>，'
                '所以 #162 禁止 projects.&lt;项目&gt;.rotation。本页对它只读。</p>')
    projects = data.get("project_names") or []
    if not projects:
        body.append(warnings([("没有可覆盖的项目：allowlist 里还没有项目，"
                               "或画像表里没有登记任何 projects 层")],
                             level="项目覆盖"))
    else:
        rows = [[html.escape(row["project"]), html.escape(row["role"]),
                 ("（继承全局）" if row["layer"] != "override"
                  else html.escape(row["model"])),
                 ("" if row["layer"] != "override" else html.escape(row["effort"])),
                 html.escape(LAYER_WORDS.get(row["layer"], row["layer"]))]
                for row in data.get("project_rows") or []]
        body.append(table(["项目", "角色", "model（项目）", "effort", "层"], rows,
                          caption=f"{len(projects)} 个项目的角色模型",
                          empty="没有（项目, 角色）格子"))
    body.append(f'<p class="hint">{html.escape(data.get("note") or "")}</p>')
    body.append('<p class="hint">改后生效：模型在**会话创建时**确定，'
                '所以是「下次派单起生效」，在飞会话不变。</p>')
    return "".join(body)


__all__ = ["LAYER_WORDS", "choices", "render", "view"]
