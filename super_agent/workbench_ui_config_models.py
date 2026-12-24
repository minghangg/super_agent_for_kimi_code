"""The model-assignment section of the configuration page: three layers, one screen (#180).

Why this module exists
----------------------
#180 asks the page to answer two questions side by side: 「每个角色现在跑什么模型」
and 「每个项目的这个角色覆盖了没有」. The answer is
:func:`super_agent.workbench_config_table.matrix` — one computation, shared with
nothing else — and this module only escapes it. It lives beside
:mod:`super_agent.workbench_ui_config_layers` for the same reason that one does:
#179 pushed :mod:`super_agent.workbench_ui_config_page` past the 300-logic-line
target, and a section is the unit that file splits by.

Two rendering rules:

* **「继承全局」 is printed as words, not as the inherited value.** Copying the
  value into the cell would look identical to an override and would hide the one
  fact the operator needs: whether changing the global row moves this project.
* **「未登记」 is a third state, not a flavour of inheritance.** A project the
  allowlist names but the profile table never declares answers ``UnknownProject``
  on an explicit ``--project`` (#162 判据 5), so its cell must not read as a
  promise (QA r2 P1-1).
* **The dropdowns come from one catalog.** :func:`super_agent.workbench_config_table.catalog_problem`
  and this module both read ``dispatch_cli.load_catalog()`` — the reader the
  dispatcher validates against — so the page cannot offer a model the dispatcher
  would refuse. A catalog that cannot be read prints its reason and the fields
  fall back to free text; it never renders an empty dropdown that reads as "you
  have no models" (#148).

Nothing here writes and nothing here decides a layer.
"""
from __future__ import annotations

import html

from . import workbench_config_table as models
from .workbench_ui_page import kv, table, warnings

#: The three layers as the words the page prints. ``builtin`` is the only one
#: that is not a row in the file, which is why it says so.
LAYER_WORDS = {
    "override": "项目覆盖",
    "global": "继承全局",
    "builtin": "内置默认",
    # Not one of the three layers: the project is not declared, so an explicit
    # ``--project`` is refused rather than answered from any layer.
    "undeclared": "未登记",
}


def choices(catalog=None) -> dict:
    """``{"model": [...], "effort": [...]}``, or ``{"problem": reason}``.

    Flattened across providers because the form posts one value; the provider is
    implicit in the alias, which is what ``--model`` takes.

    A failure returns its **reason** rather than an empty dict (QA P1-2): the
    caller that renders the section must be able to say 「拉不到模型清单」 for the
    same reason the page's older model section does (#148). An empty answer with
    no sentence reads as "this machine has no models", which is a different fact.
    """
    if catalog is None:
        try:
            from . import dispatch_cli

            catalog = dispatch_cli.load_catalog()
        except Exception as exc:                   # noqa: BLE001  returned as a reason
            return {"problem": f"拉不到模型清单：{type(exc).__name__}: {exc}"}
    try:
        aliases = list(catalog.aliases)
        efforts: list[str] = []
        for alias in aliases:
            for effort in catalog.efforts_of(alias):
                if effort not in efforts:
                    efforts.append(effort)
    except (AttributeError, TypeError) as exc:
        return {"problem": f"模型目录形状不对：{type(exc).__name__}: {exc}"}
    if not aliases:
        return {"problem": "kimi-code 配置里没有声明任何模型"}
    return {"model": aliases, "effort": efforts}


def view(doc: dict, root, catalog=None) -> dict:
    """The matrix, the rotation, the dropdown choices and their separate reasons.

    Three failures are three facts and get three keys (QA P1-2). They arrived on
    one key first, so a broken **project table** was printed under the heading
    「模型清单」 and a genuinely unreadable catalog printed nothing at all:
    a section that mixes two subjects under one label teaches the operator to
    trust the wrong sentence.
    """
    names, project_problem = _project_names(root, doc)
    got = models.matrix(root, doc, names)
    catalog_choices = choices(catalog)
    got["catalog_problem"] = str(catalog_choices.get("problem") or "")
    got["choices"] = catalog_choices if not got["catalog_problem"] else {}
    got["project_problem"] = project_problem
    return got


def _project_names(root, doc: dict) -> tuple[list[str], str]:
    """The allowlist's project names, or ``([], reason)``.

    Read through the write half's reader rather than the page's, because the
    matrix has to show the projects this page can write overrides for; a project
    visible only in ``model_profiles.json`` is unioned in by
    :func:`super_agent.workbench_config_table.matrix` itself.
    """
    from . import workbench_config_projects as projects

    try:
        table_doc = projects.read_project_table(root, doc)
    except (OSError, ValueError) as exc:
        return [], f"项目表读不出，项目列可能不全：{type(exc).__name__}: {exc}"
    return [str(name) for name in (table_doc.get("projects") or {})], ""


def render(data: dict) -> str:
    """全局角色表、worker 轮换、每项目覆盖表，然后是可写操作的说明。

    The verdict line is about the **dispatcher**, not the file layout: 「存在」
    plus 「派单器采纳」 is the pair that answers 「我改的行会不会生效」. A file that
    exists and is rejected says so, and the rows below then show the built-in
    defaults — the values the dispatcher will actually use — with the reason
    printed above them (P0).
    """
    body = ["<h2>模型分配（全局角色 ＋ 项目×角色）</h2>"]
    if not data.get("exists"):
        verdict = "不存在：派单用内置默认，首次保存会创建"
    elif data.get("accepted"):
        verdict = "存在，派单器采纳"
    else:
        verdict = "存在，但派单器**整表拒收**，下面显示的是内置默认"
    body.append(kv([("画像表", data.get("path") or "（未配置）"),
                    ("派单器是否采纳", verdict)]))
    if data.get("problem"):
        body.append(warnings([data["problem"]], level="模型表"))
    if data.get("project_problem"):
        body.append(warnings([data["project_problem"]], level="项目表"))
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
                '所以 #162 禁止 projects.&lt;项目&gt;.rotation。'
                '可在下方「改轮换档位」表单提交全局 rotation；项目级仍拒绝。</p>')
    projects = data.get("project_names") or []
    if not projects:
        body.append(warnings([("没有可覆盖的项目：allowlist 里还没有项目，"
                               "或画像表里没有登记任何 projects 层")],
                             level="项目覆盖"))
    else:
        rows = [[html.escape(row["project"]), html.escape(row["role"]),
                 _model_cell(row), _effort_cell(row), _layer_cell(row)]
                for row in data.get("project_rows") or []]
        body.append(table(["项目", "角色", "model（项目）", "effort", "层"], rows,
                          caption=f"{len(projects)} 个项目的角色模型",
                          empty="没有（项目, 角色）格子"))
    body.append(f'<p class="hint">{html.escape(data.get("note") or "")}</p>')
    body.append('<p class="hint">改后生效：模型在**会话创建时**确定，'
                '所以是「下次派单起生效」，在飞会话不变。</p>')
    return "".join(body)


def _model_cell(row: dict) -> str:
    """The model column for one (project, role) cell.

    「未登记」 is not 「继承全局」 (QA r2 P1-1): an explicit ``--project`` asking
    for a project the table never declares raises ``UnknownProject``, so this cell
    would be a promise the dispatcher breaks. The value is still printed — the
    operator needs to know what inheritance *would* give — but the label says the
    dispatch will not land until the project is declared.
    """
    if row["layer"] == "override":
        return html.escape(row["model"])
    if row["layer"] == "undeclared":
        source = row.get("inherits_from")
        word = "继承全局" if source == "global" else "内置默认"
        return f"（未登记；将{word}）"
    return "（继承全局）"


def _effort_cell(row: dict) -> str:
    """Only an override carries its own effort; an inherited row has none of its own."""
    return html.escape(row["effort"]) if row["layer"] == "override" else ""


def _layer_cell(row: dict) -> str:
    """The 层 column, with the dispatcher's verdict for an undeclared project."""
    if row["layer"] == "undeclared":
        return html.escape("未登记：--project 会拒")
    return html.escape(LAYER_WORDS.get(row["layer"], row["layer"]))


__all__ = ["LAYER_WORDS", "choices", "render", "view"]
