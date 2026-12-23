"""The configuration page's write half: rows a person reads, forms that preview (#151).

Why this module exists
----------------------
The read half (:mod:`super_agent.workbench_ui_page`) shows declared values; #151
adds seventeen rows that were previously only findable by reading code (ports,
thresholds, charters, permissions) and six operations that change files. Both are
one subject — "the configuration, and what changing it would do" — and they must
not be folded into a page module that already renders three other pages.

Three deliberate absences, each a decision:

* **no ``<script>``.** The page's own rule (``tests/test_workbench_ui.py``) is
  that a local page renders with no external asset; the write controls are plain
  forms, and the *result* of a preview is shown as a rendered table the operator
  reads before confirming. A confirm step that needed JavaScript to appear would
  be a confirm step that silently disappears when a script fails.
* **no token in a form.** The access token is in the cookie after the first
  visit, so a form posts with no credential visible; the CSRF header a plain form
  cannot set is the reason the confirm step is rendered as a **copyable command**
  rather than only as a button. A button that cannot carry the header would fail
  with 403 and read as a bug.
* **no invented fields.** Every row comes from a view function; a table with no
  rows prints the view's own ``problem`` sentence instead of an empty body.

Nothing here writes, and nothing here decides what is writable: the list of
operations is :data:`super_agent.workbench_config_service.OPERATIONS`, so a new
operation appears here without a second place to edit.
"""
from __future__ import annotations

import html
from pathlib import Path

from . import workbench_ui_config_forms as forms
from . import workbench_ui_config_layers as layer_section
from . import workbench_ui_config_models as model_section
from . import workbench_ui_credentials as credential_view
from .workbench_ui_page import kv, page, table, warnings
from .workbench_ui_write import CSRF_HEADER

#: Labels for the six writable operations, in the order a person reads them:
#: projects (the riskiest), then roles, then display, then model, then the bin,
#: then the two imports.
OPERATION_LABELS = {
    "project_add": ("新增项目", "D2",
                    {"name": "项目短名", "repo": "owner/repo", "cwd": "项目工作目录"}),
    "project_remove": ("移除项目", "D4", {"name": "项目短名"}),
    "project_update": ("改项目配置", "D3",
                       {"name": "项目短名", "mode": "observe / assist"}),
    "role_update": ("改角色前缀／别名", "R1",
                    {"role": "角色名", "aliases": "别名（逗号分隔）"}),
    "display_tz_update": ("改显示时区", "T1", {"display_tz": "时区名"}),
    # #180: 全局角色模型与项目×角色覆盖是同一张表的两个落点，所以是两个操作：
    # 给 project 就写到该项目，不给就写全局；清覆盖是第三种意图，单独一条。
    "model_update": ("改角色模型", "M3",
                     {"role": "角色名", "project": "项目短名（留空＝全局）",
                      "model": "模型", "effort": "effort"}),
    "model_project_clear": ("清除项目覆盖（回到继承全局）", "M5",
                            {"project": "项目短名", "role": "角色名"}),
    "trash_root_update": ("改回收站地址", "P3", {"trash_root": "绝对路径"}),
    # #179's two root writes are in this table rather than beside it: both are
    # 「set one declared path」, which is the subject this table is a list of.
    "charter_repo_root_update": ("改工作仓层根", "L1", {"repo_root": "绝对路径"}),
    "charter_project_root_update": ("改项目层根", "L2",
                                    {"project_root": "绝对路径"}),
    "legacy_ui_keys_migrate": ("迁移 engine 历史 UI 键", "N-05",
                               {"overwrite_ui": "冲突时显式覆盖（true）"}),
}

#: The two imports, which take a body from a file rather than from fields. The
#: rule import is here with them: its body is an exported ``rules`` object, and a
#: form of fields would misrepresent a whole directory as one value.
IMPORT_LABELS = {
    "config_import": ("导入配置", "C2", "粘贴导出的 JSON（files 对象）"),
    "ledger_import": ("导入台账", "G2", "粘贴导出的 JSONL 文本"),
    "rules_import": ("导入规则层", "C3", "粘贴导出包的 rules 对象（只导两层）"),
}


def view(insp: dict) -> dict:
    """Everything this page renders: the seventeen rows and the forms.

    Split from the renderer for the same reason every other page is: the view is
    where a read happens and a failure is a sentence, the renderer only escapes.
    """
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp.get("errors") or []),
                "warnings": list(insp.get("warnings") or [])}
    from . import workbench_ui_config_view as cv

    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    from . import workbench_ui_config

    doc, problem = workbench_ui_config.document(cfg)
    matrix = model_section.view(doc, root)
    from . import workbench_engine_config as engine_mod
    from . import workbench_ui_legacy as legacy_ops

    engine_ctx = engine_mod.from_inspect(insp, root=root)
    engine_doc = engine_ctx.get("document") or {}
    effective = engine_mod.effective(engine_doc)
    warnings = list(insp.get("warnings") or [])
    for line in legacy_ops.warnings_for_doc(engine_doc, root):
        if line not in warnings:
            warnings.append(line)
    if engine_ctx.get("problem"):
        warnings.append(engine_ctx["problem"])
    return {
        "ok": True,
        "warnings": warnings,
        "document_problem": problem,
        "root": root,
        "engine_config": engine_mod.public(engine_ctx),
        "ports": cv.ports(engine_doc, effective),
        "legacy_ui": legacy_ops.page_section(root, engine_doc),
        "paths": cv.paths(doc, root),
        "trash": cv.trash(doc, root),
        "models": cv.models(doc, root=root),
        # #180: the three-layer view. One section, one computation
        # (``workbench_config_models.matrix``); this page only escapes it.
        "model_matrix": matrix,
        "thresholds": cv.thresholds(doc),
        "charters": cv.charters(doc),
        "auth": cv.auth(root),
        "project_credentials": credential_view.section(root),
        "permissions": cv.permissions(),
        "ledger": cv.ledger(root, doc, config_path=cfg),
        "operations": cv.operations(root),
        "writable": OPERATION_LABELS,
        "imports": IMPORT_LABELS,
        "layers": layer_section.view(doc, root),
        # Ruling B asks every writable field to carry its class **on the page**.
        # The class is a property of the plan, so it is read from the planner
        # rather than typed beside the label: a table of labels cannot drift from
        # what an apply actually reports.
        "restart": restart_classes(doc),
        "csrf": CSRF_HEADER,
        # Only the two families with a closed value set get a dropdown; every
        # other field is a free string (a path, a zone, an alias list). The
        # catalog is read **once** (in ``model_section.view``) and shared, so the
        # dropdown and the section's own 「清单读不出」 sentence cannot disagree.
        "choosable": choosable_fields(matrix.get("choices") or {}),
    }


def choosable_fields(choices: dict) -> dict:
    """``operation -> {field -> options}`` for the inputs that are selections.

    Keyed by **operation and then field**, not by field name alone (QA P1-1). The
    same field name means different things to different writers: ``role_update``
    accepts ``worker`` (a worker's aliases and prefix are ordinary configuration)
    while ``model_update`` refuses it — a worker's model comes from the rotation,
    so ``profiles.worker`` would be a key nothing reads. One shared list had to be
    either too narrow (worker unreachable on the page while the route answered it)
    or too wide (a dropdown offering a value the route rejects).

    ``choices`` is the catalog's own answer
    (:func:`super_agent.workbench_ui_config_models.choices`); an empty one leaves
    the model fields as text inputs, because a dropdown built from nothing offers
    no model and reads as "you have none".
    """
    from . import role_config

    every_role = list(role_config.BUILTIN_ROLES)
    model_roles = [r for r in every_role if r != "worker"]
    catalog = {name: list(choices[source])
               for name, source in (("model", "model"), ("effort", "effort"))
               if source in choices}
    return {
        "role_update": {"role": every_role},
        "model_update": {"role": model_roles, **catalog},
        "model_project_clear": {"role": model_roles},
    }


def restart_classes(doc: dict) -> dict:
    """``operation -> restart class`` for every writable operation.

    Read from the plan with an **empty body**: a planner that refuses an empty
    body still answers its class, because :func:`super_agent.workbench_config_plan.plan`
    carries ``restart`` on refusals too — that is exactly what 判据 9 needs, and
    reading it here keeps the page from holding a second copy of the mapping.
    """
    from . import workbench_config_service as service

    out = {}
    for operation in list(service.OPERATIONS) + list(service.READ_ONLY_OPERATIONS):
        made = service.plan(_any_root(), doc, operation, {})
        evidence = made.get("evidence") or {}
        out[operation] = str(evidence.get("restart") or "")
    return out


def _any_root() -> Path:
    """A root only the planners' *class* answer depends on — never written to."""
    return Path(".")


def render(data: dict) -> str:
    """The whole page: read-only rows first, then the forms."""
    if not data.get("ok"):
        return page("配置与写操作",
                    warnings(list(data.get("errors") or ["没有可显示的配置"]),
                             level="未能读取"), here="config-write")
    body = [warnings(data.get("warnings") or [])]
    if data.get("document_problem"):
        body.append(warnings([data["document_problem"]], level="配置"))
    body.append('<p class="hint">写操作一律 preview → 看 diff → 带 confirm:true 再 apply；'
                '写前自动备份，失败按字节回滚。GET 仍然零写入。</p>')
    body.append(_ports(data["ports"]))
    from . import workbench_ui_legacy as legacy_ops

    body.append(legacy_ops.render(data.get("legacy_ui") or {}))
    body.append(_paths(data["paths"], data["trash"]))
    body.append(model_section.render(data["model_matrix"] or {}))
    body.append(_models(data["models"]))
    body.append(_thresholds(data["thresholds"]))
    body.append(layer_section.render(data))
    body.append(_charters(data["charters"]))
    body.append(_auth(data["auth"]))
    body.append(credential_view.render(data.get("project_credentials") or {},
                                       table=table, warnings=warnings))
    body.append(_permissions(data["permissions"]))
    body.append(_ledger(data["ledger"], data["operations"]))
    body.append(forms.render(data))
    return page("配置与写操作", "".join(body), here="config-write")


# ---------------------------------------------------------------- read sections
def _ports(rows: list[dict]) -> str:
    body = ["<h2>端口（P1，只读）</h2>"]
    body.append(table(
        ["名称", "配置键", "当前值", "默认", "来源", "本机是否在监听", "用途"],
        [[html.escape(r["name"]), html.escape(r["key"]), str(r["value"]),
          str(r["default"]), "配置" if r["declared"] else "默认",
          "是" if r["listening"] else "否", html.escape(r["role"])] for r in rows],
        caption="四个 loopback 端口", empty="没有端口"))
    body.append('<p class="hint">「在监听」只是本地 TCP 握手成功，不等于本部署在监听；'
                '改端口归 #156 与各单自身配置节。</p>')
    return "".join(body)


def _paths(rows: list[dict], trash: dict) -> str:
    body = ["<h2>路径（P2／P3）</h2>"]
    body.append(table(
        ["名称", "配置键", "声明值", "生效值", "随根推导", "用途"],
        [[html.escape(r["name"]), html.escape(r["key"]),
          html.escape(r["declared"] or "（未配置）"), html.escape(r["effective"] or "—"),
          "是" if r["derived_from_root"] else "否", html.escape(r["role"])]
         for r in rows], caption="声明的路径", empty="没有路径"))
    body.append(table(
        ["回收站", "地址", "来源", "存在", "可写", "问题"],
        [[html.escape("生效值"), html.escape(trash["path"]),
          html.escape(trash["source"]), "是" if trash["exists"] else "否",
          "是" if trash["writable"] else "否", html.escape(trash["problem"] or "—")]],
        caption="回收站地址", empty="没有回收站"))
    body.append('<p class="hint">回收站全局共用（不分项目）；未配置时用 &lt;root&gt;/trash。</p>')
    return "".join(body)


def _models(models: dict) -> str:
    """Only what the model-assignment section does not already show (QA P1-3/P2).

    This section used to print the profile-table path, the rotation and every
    role's profile. #180's section prints all three — and prints the path by a
    rule that also finds the layout default, so the two disagreed about one file:
    「存在」 here, 「（未配置，用内置）」 forty lines down. Two verdicts on one fact
    are worse than one section with a gap.

    What stays is the catalog listing, which the assignment section does not
    show: provider, supported efforts and default effort per alias. That is a
    different subject — 「这台机器能用哪些模型」 rather than 「哪个角色现在跑哪个」.
    """
    body = ["<h2>可用模型（本机清单）</h2>"]
    available = models["available"]
    if not available.get("ok"):
        # 判据（模型项）：a failed fetch shows the reason, never an empty list.
        body.append(warnings([available.get("problem") or "拉取可用模型失败"],
                             level="可用模型"))
    else:
        body.append(f'<p class="hint">kimi-code 可用模型 {len(available["models"])} 个，'
                    f'provider {len(available["providers"])} 个；'
                    '角色与项目怎么分配见上一段。</p>')
        body.append(table(
            ["model", "provider", "efforts", "默认 effort"],
            [[html.escape(r["model"]), html.escape(r["provider"]),
              html.escape(" / ".join(r["efforts"]) or "—"),
              html.escape(r["default_effort"] or "—")]
             for r in available["models"]], caption="可用模型", empty="没有可用模型"))
    return "".join(body)


def _thresholds(data: dict) -> str:
    body = ["<h2>阈值（T2／T3，只读）</h2>"]
    body.append(table(
        ["组", "名称", "值", "默认", "来源", "说明"],
        [[html.escape(r["group"]), html.escape(r["name"]), str(r["value"]),
          str(r.get("default", "")), html.escape(r.get("source", "代码")),
          html.escape(r.get("problem") or r["note"])] for r in data["rows"]],
        caption="生效阈值", empty="没有阈值"))
    body.append(f'<p class="hint">{html.escape(data["note"])}</p>')
    return "".join(body)


def _charters(data: dict) -> str:
    body = ["<h2>章程（R2，只读）</h2>"]
    if not data.get("ok"):
        body.append(warnings([data.get("problem") or "章程目录不可读"], level="章程"))
        return "".join(body)
    body.append(table(
        ["章程", "路径", "字节"],
        [[html.escape(r["name"]),
          html.escape(r["problem"] or r["path"]), str(r["bytes"])]
         for r in data["rows"]], caption="章程文件", empty="没有章程"))
    body.append(f'<p class="hint">{html.escape(data["note"])}</p>')
    return "".join(body)


def _auth(data: dict) -> str:
    body = ["<h2>凭据目录（A1，只读）</h2>"]
    if not data.get("ok"):
        body.append(warnings([data.get("problem") or "auth/ 不可读"], level="凭据"))
        body.append(f'<p class="hint">{html.escape(data["note"])}</p>')
        return "".join(body)
    body.append(table(
        ["文件", "字节", "类型"],
        [[html.escape(r["name"]), str(r["bytes"]),
          "目录" if r["is_dir"] else "文件"] for r in data["rows"]],
        caption="auth/ 清点", empty="auth/ 是空的"))
    body.append(f'<p class="hint">已配置：{"是" if data["configured"] else "否"}；'
                f'{html.escape(data["note"])}</p>')
    return "".join(body)


def _permissions(data: dict) -> str:
    body = ["<h2>角色权限（A2，只读）</h2>"]
    body.append(table(
        ["角色", "评论前缀", "交付前缀"],
        [[html.escape(r["role"]), html.escape(r["prefix"]),
          html.escape(r["delivery_prefix"] or "—")] for r in data["rows"]],
        caption="角色与前缀", empty="没有角色"))
    body.append(f'<p class="hint">可用动作 {len(data["actions"])} 个：'
                f'{html.escape("、".join(data["actions"]))}。'
                f'{html.escape(data["note"])}</p>')
    return "".join(body)


def _ledger(ledger: dict, operations: dict) -> str:
    body = ["<h2>台账与既有操作（G／E）</h2>"]
    if ledger.get("ok"):
        body.append(kv([("台账", ledger["path"]), ("行数", str(ledger["rows"])),
                        ("坏行", str(ledger["skipped"])),
                        ("字节", str(ledger.get("bytes") or 0))]))
        if ledger["skipped"]:
            body.append(warnings([f"{ledger['skipped']} 行不可解析：导出时会跳过并计数"],
                                 level="台账坏行"))
    else:
        body.append(warnings([ledger.get("problem") or "台账不可读"], level="台账"))
    body.append(table(
        ["操作", "类别", "说明"],
        [[html.escape(r["name"]), html.escape(r["kind"]), html.escape(r["note"])]
         for r in operations["rows"]], caption="可执行的配置操作", empty="没有操作"))
    return "".join(body)


# --------------------------------------------------------------------- forms
__all__ = ["IMPORT_LABELS", "OPERATION_LABELS", "render", "view"]
