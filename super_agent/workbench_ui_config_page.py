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
    "model_update": ("改角色模型", "M3",
                     {"role": "角色名", "model": "模型", "effort": "effort"}),
    "trash_root_update": ("改回收站地址", "P3", {"trash_root": "绝对路径"}),
}

#: The two imports, which take a body from a file rather than from fields.
IMPORT_LABELS = {
    "config_import": ("导入配置", "C2", "粘贴导出的 JSON（files 对象）"),
    "ledger_import": ("导入台账", "G2", "粘贴导出的 JSONL 文本"),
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
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "document_problem": problem,
        "root": root,
        "ports": cv.ports(doc),
        "paths": cv.paths(doc, root),
        "trash": cv.trash(doc, root),
        "models": cv.models(doc, root=root),
        "thresholds": cv.thresholds(doc),
        "charters": cv.charters(doc),
        "auth": cv.auth(root),
        "permissions": cv.permissions(),
        "ledger": cv.ledger(root, doc, config_path=cfg),
        "operations": cv.operations(root),
        "writable": OPERATION_LABELS,
        "imports": IMPORT_LABELS,
        # Ruling B asks every writable field to carry its class **on the page**.
        # The class is a property of the plan, so it is read from the planner
        # rather than typed beside the label: a table of labels cannot drift from
        # what an apply actually reports.
        "restart": restart_classes(doc),
        "csrf": CSRF_HEADER,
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
    body.append(_paths(data["paths"], data["trash"]))
    body.append(_models(data["models"]))
    body.append(_thresholds(data["thresholds"]))
    body.append(_charters(data["charters"]))
    body.append(_auth(data["auth"]))
    body.append(_permissions(data["permissions"]))
    body.append(_ledger(data["ledger"], data["operations"]))
    body.append(_forms(data))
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
    body = ["<h2>模型（画像与可用清单）</h2>"]
    body.append(kv([("画像表", models["profiles_file"] or "（未配置，用内置）")]))
    if models.get("problem"):
        body.append(warnings([models["problem"]], level="模型"))
    rotation = models["rotation"] or models["builtin_rotation"]
    rows = [[html.escape(str(r.get("model") or "")), html.escape(str(r.get("effort") or ""))]
            for r in rotation if isinstance(r, dict)]
    body.append(table(["model", "effort"], rows,
                      caption="worker 轮换", empty="没有轮换档位"))
    profiles = [[html.escape(name), html.escape(str(spec.get("model") or "")),
                 html.escape(str(spec.get("effort") or "")),
                 html.escape(str(spec.get("thinking") or "—"))]
                for name, spec in sorted((models["profiles"] or {}).items())
                if isinstance(spec, dict)]
    body.append(table(["角色", "model", "effort", "thinking"], profiles,
                      caption="角色画像", empty="文件里没有角色画像（用内置默认）"))
    available = models["available"]
    if not available.get("ok"):
        # 判据（模型项）：a failed fetch shows the reason, never an empty list.
        body.append(warnings([available.get("problem") or "拉取可用模型失败"],
                             level="可用模型"))
    else:
        body.append(f'<p class="hint">kimi-code 可用模型 {len(available["models"])} 个，'
                    f'provider {len(available["providers"])} 个。</p>')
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
def _forms(data: dict) -> str:
    """One section per writable operation, plus a copyable confirm command.

    The command is the **contract**: it shows the method, the header and the
    ``confirm: true`` body in one line, so the operator sees exactly what a write
    is before running it. A button alone could not carry the CSRF header and would
    fail with 403, which is why the confirmation is a command rather than a click.
    """
    body = ["<h2>写操作（#151）</h2>"]
    body.append('<p class="hint">每个操作先 <code>preview</code> 看 diff；'
                '确认后带 <code>"confirm": true</code> 调 <code>apply</code>。</p>')
    for operation, (title, tag, fields) in data["writable"].items():
        body.append(_form(operation, title, tag, fields, data["csrf"],
                          data["restart"].get(operation, "")))
    for operation, (title, tag, hint) in data["imports"].items():
        body.append(_form(operation, title, tag,
                          {"file": hint, "repo": "项目 owner/repo（台账必填）"},
                          data["csrf"], data["restart"].get(operation, "")))
    return "".join(body)


#: Ruling B's three classes as the words the page prints. The value comes from
#: the plan (:func:`super_agent.workbench_config_plan.plan`); this table only
#: names it, so a new class is refused by :func:`_marker` rather than rendered as
#: an empty badge.
RESTART_WORDS = {
    "immediate": "立即生效（引擎每轮读这张表）",
    "restart": "改后需重启引擎",
    "next_dispatch": "下次派单起生效",
}


def _marker(restart: str) -> str:
    """The 「需重启／立即生效」 badge for one operation (裁定 B, 判据 9).

    Every writable field carries one: the page used to leave ``restart`` in the
    JSON and print nothing beside the input, so 裁定 B's 「每个可写字段旁必须有
    标记」 was only true for a caller reading the API (QA P1-1). An unknown class
    is printed verbatim rather than dropped — a badge that vanishes is the failure
    this check exists for.
    """
    text = RESTART_WORDS.get(restart, restart or "未标注（缺陷）")
    cls = "state--ok" if restart == "immediate" else "state--warn"
    return f'<span class="state {cls}">{html.escape(text)}</span>'


def _form(operation: str, title: str, tag: str, fields: dict, csrf: str,
          restart: str = "") -> str:
    ident = f"{operation}-{tag}"
    inputs = []
    for name, label in fields.items():
        inputs.append(
            f'<label for="{html.escape(ident)}-{html.escape(name)}">'
            f'{html.escape(label)} {_marker(restart)}</label>'
            f'<input id="{html.escape(ident)}-{html.escape(name)}" '
            f'name="{html.escape(name)}" autocomplete="off">')
    command = (f"curl -X POST 'http://127.0.0.1:58733/api/config/"
               f"{operation}/preview.json?t=&lt;token&gt;' "
               f"-H 'Content-Type: application/json' -H '{csrf}: 1' "
               f"-d '{{...}}'")
    return (f'<section class="block" aria-labelledby="{html.escape(ident)}">'
            f'<h3 id="{html.escape(ident)}">{html.escape(title)}'
            f'<span class="tag">{html.escape(tag)}</span></h3>'
            '<div class="grid">' + "".join(inputs) + "</div>"
            f'<p class="hint">preview：<code>{command}</code></p>'
            f'<p class="hint">确认时把 URL 里的 <code>preview</code> 换成 '
            f'<code>apply</code>，并在请求体加 <code>"confirm": true</code>。</p>'
            "</section>")


__all__ = ["IMPORT_LABELS", "OPERATION_LABELS", "RESTART_WORDS", "render",
           "view"]
