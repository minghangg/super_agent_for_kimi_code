"""The four rule-layer operations the configuration centre carries (#179).

Merged in from ``workbench_config_inventory`` (2026-12-09): 判据 3's coverage
table. It lives here because this module is the rule-layer page, and 「哪一项
由哪个操作覆盖」 is that page's own answering of 判据 3 — a separate file only
meant a reader of the page had to find a second module to see the table.

Why this module exists
----------------------
The charter layers already have an owner (:mod:`super_agent.charters`): it
decides which directories are the workbench and project layers and which session
name reads how many. What #179 adds is the opposite direction — an operator
changing those roots **and** carrying the files between machines — and that is a
different subject from the nine single-field writes in
:mod:`super_agent.workbench_config_ops`. Two of the four operations answer a
question (「这个角色读哪几个文件」, 「这个根会用到哪些规则」) and two write one key,
so they live together rather than inside the file that also owns roles, display
and the bin.

The scope is the issue's 判据 2, and it is enforced in three places rather than
documented once: :func:`super_agent.workbench_config_rules.layer_roots` names
only ``repo``/``project``, :func:`~super_agent.workbench_config_rules.import_problem`
refuses any other layer name, and :func:`~super_agent.workbench_config_rules.inside_global`
refuses a root that would land in this package's own ``rules/``.

Every answer is computed from the **document being edited** and the candidate
value, never from this process's configuration: a page that inspects another
deployment reports that deployment (the rule
:func:`super_agent.workbench_config_rules.layer_roots` documents).
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_config_rules as rules
from .workbench_config_plan import IMMEDIATE, NEEDS_RESTART, plan
from .workbench_result import result

#: Fields the service adds to a plan body, so a planner must not read them as
#: "a field this operation does not own". Spelled once: ``confirm`` is the one that
#: broke both root writes (QA P0-1), and the next reserved field inherits the fix.
RESERVED_FIELDS = ("confirm",)

#: The session names the layer view answers for: one per project-bound role plus
#: the deployment-bound ones, so 「3 层还是 4 层」 is answerable for every shape.
PREVIEW_NAMES = ("wk-config-centre", "qa-config-centre", "at-config-centre",
                 "pm-config-centre", "supervisor-config-centre")


def _charter_root_problem(path) -> str:
    """Why ``path`` may not be a charter root the page writes; ``""`` when it may."""
    if path is None:
        return ""
    if not path.is_dir():
        return f"目录不存在：{path}（先建目录再设根，或导入时由本操作创建）"
    if rules.inside_global(path):
        return (f"{path} 是本仓的全局层 rules/：它由 git 更新，"
                "写在这里会让导入改脏 rules/charters/（判据 2）")
    return ""


def _root_plan(root, doc: dict, body: dict, *, key: str, label: str) -> dict:
    """The shared shape of the two root writes: validate, then declare one key."""
    raw = str(body.get(key) or "").strip()
    # ``confirm`` is the service's own field, not this operation's: it arrives on
    # every apply because ``apply()`` requires it, so counting it as "an extra
    # field of this operation" made both root writes unsaveable (QA P0-1).
    edited = {k: v for k, v in (body or {}).items()
              if k != key and k not in RESERVED_FIELDS}
    if edited:
        # Checked before the path: a body carrying a field this operation does
        # not own is wrong in shape, and answering "that directory is missing"
        # would send the operator to fix a path for a request to re-send anyway.
        return plan(target="config/agent.json", document=doc, restart=IMMEDIATE,
                    code="unknown_field",
                    errors=[f"只改 {key}：收到多余的字段 {sorted(edited)}"])
    candidate = rules.resolve(raw, root)
    problem = _charter_root_problem(candidate)
    if problem:
        return plan(target="config/agent.json", document=doc, restart=IMMEDIATE,
                    code="bad_root", errors=[problem])
    updated = _set_charter(doc, key, raw)
    before = _charter_value(doc, key)
    if before == raw:
        return plan(target="config/agent.json", document=doc, restart=IMMEDIATE,
                    code="no_change", errors=[f"{label} 未变化：{raw or '（未配置）'}"])
    return plan(target="config/agent.json", document=updated, restart=IMMEDIATE,
                warnings=_root_warnings(root, doc, updated, candidate, key, label),
                extra={"charter_key": key, "value": raw,
                       "layers": _layer_rows(root, updated)})


def _set_charter(doc: dict, key: str, value: str) -> dict:
    """``doc`` with ``charter.<key>`` set; an empty value removes the key."""
    import json

    out = json.loads(json.dumps(doc))
    charter = out.setdefault("charter", {})
    if value:
        charter[key] = value
    else:
        charter.pop(key, None)
    return out


def _charter_value(doc: dict, key: str) -> str:
    charter = (doc or {}).get("charter") if isinstance(doc, dict) else None
    return str((charter or {}).get(key) or "").strip()


def _layer_rows(root, doc: dict) -> list[dict]:
    """One row per preview name: how many layers it reads, and which files."""
    from . import charters

    roots = rules.layer_roots(root, doc)
    rows = []
    for name in PREVIEW_NAMES:
        try:
            layers = charters.charter_layers(
                name, str(root),
                repo=str(roots["repo"]) if roots["repo"] else "",
                project=str(roots["project"]) if roots["project"] else "")
        except charters.CharterMissing as exc:
            rows.append({"name": name, "layers": 0, "files": [], "problem": str(exc)})
            continue
        rows.append({"name": name, "layers": sum(1 for path in layers if path),
                     "files": layers, "problem": ""})
    return rows


def _root_warnings(root, doc: dict, updated: dict, candidate, key: str,
                   label: str) -> list[str]:
    """What changing a root does that the operator should read before confirming."""
    warnings = [(f"{label} 是派单／会话创建的读取位：改后**新建的会话**按新层读取，"
                 "在飞会话不变")]
    layer = "project" if key == "project_root" else "repo"
    current = rules.layer_roots(root, doc).get(layer)
    if current != candidate:
        warnings.append(f"旧目录的内容**不迁移**：{current or '（未配置）'} 原地不动")
    if candidate is not None and not rules.files(candidate):
        warnings.append(f"{candidate} 下没有 .md：这一层对任何角色都不生效")
    if layer == "project":
        rows = _layer_rows(root, updated)
        if rows and all(not row["files"][3] for row in rows):
            warnings.append("项目层对所有预演角色都是空的：项目层目录由 "
                            "charter.project_root 或未配置时的 <项目>/.kimi/rules 决定")
    return warnings


def charter_repo_root_update(root, doc: dict, body: dict) -> dict:
    """Write ``charter.repo_root`` — the workbench layer every role reads."""
    return _root_plan(root, doc, body, key="repo_root", label="工作仓层根")


def charter_project_root_update(root, doc: dict, body: dict) -> dict:
    """Write ``charter.project_root`` — the project layer project-bound roles read."""
    return _root_plan(root, doc, body, key="project_root", label="项目层根")


def layer_view(root, doc: dict) -> dict:
    """The layer answer itself: rows per role, the two roots, the files per layer.

    One function for both readers — the operation above and the page — because a
    page that computed its own list would be the second answer to 「这个角色读
    什么」 that this whole module exists to prevent. The migration checklist rides
    in the same answer (#179 第 4 项): the two questions are asked on one screen.
    """
    from . import workbench_config_service as service

    roots = rules.layer_roots(root, doc)
    return {"rows": _layer_rows(root, doc),
            "inventory": rows(service.OPERATIONS,
                                        service.READ_ONLY_OPERATIONS),
            "repo_root": str(roots["repo"] or ""),
            "project_root": str(roots["project"] or ""),
            "layer_files": {
                layer: [name for name, _path in rules.files(path)]
                for layer, path in roots.items()},
            "migration": migration_checklist(root, doc)}


def rules_import(root, doc: dict, body: dict) -> dict:
    """C3: write the two layers' rule files from an exported package.

    The plan carries the **files** rather than a document, because a rule layer
    is a directory and the service's replace path writes one file. ``extra``
    names every target so :func:`super_agent.workbench_config_multiwrite.write_many`
    can preflight all of them before the first byte moves.
    """
    section = body.get("rules")
    problem = rules.import_problem(section)
    if problem:
        return plan(target="rules", document=doc, restart=NEEDS_RESTART,
                    code="rules_required", errors=[problem])
    writes, errors = rules.import_writes(root, doc, section)
    if errors:
        return plan(target="rules", document=doc, restart=NEEDS_RESTART,
                    code="bad_rule_file", errors=errors)
    if not writes:
        return plan(target="rules", document=doc, restart=NEEDS_RESTART,
                    code="no_files",
                    errors=["rules 里没有任何文件：导入需要至少一个 <名字>.md 正文"])
    dropped = [w for w in writes if rules.inside_global(w["path"])]
    if dropped:
        return plan(target="rules", document=doc, restart=NEEDS_RESTART,
                    code="global_layer_refused",
                    errors=[(f"{w['rel']} 会写进本仓全局层 rules/："
                             "全局层由 git 更新（判据 2）") for w in dropped])
    changed = _changed(writes)
    return plan(target="rules", document=doc, restart=NEEDS_RESTART,
                warnings=[(f"导入 {len(writes)} 个文件，其中 {len(changed)} 个内容有变化；"
                           "写前逐个目录备份，任一失败整批回滚"),
                          ("全局层 rules/ 不经这条路径：它由 git pull 更新")],
                extra={"rules_files": writes, "changed": [w["rel"] for w in changed],
                       "layers": sorted(section)})


def _changed(writes: list[dict]) -> list[dict]:
    """The writes whose bytes differ from what is on disk now."""
    from pathlib import Path

    out = []
    for item in writes:
        try:
            current = Path(item["path"]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            current = None
        if current != item["text"]:
            out.append(item)
    return out


def rules_export(root, doc: dict) -> tuple[dict, list[str]]:
    """The ``rules`` section of a config export, re-exported for one import site."""
    return rules.export_rules(root, doc)


def read_layers(root, doc: dict) -> dict:
    """The read-only endpoint's answer: which rule files each role reads now.

    A ``result`` rather than a plan, because it goes out on the export route
    (``READ_ONLY_OPERATIONS``): there is nothing to confirm and nothing to roll
    back, and answering on ``apply`` would mean the same as an export's apply,
    which is refused. The body is :func:`layer_view`'s, so the page and this
    endpoint cannot disagree.
    """
    view = layer_view(root, doc)
    return result("charter_layers_view", evidence=view,
                  warnings=[("只读：显示当前配置下每个角色读哪几个文件；改根用 "
                             "charter_repo_root_update／charter_project_root_update")])


def migration_checklist(root, doc: dict, after: dict | None = None) -> list[dict]:
    """#179 第 4 项: what this machine must do after an import.

    Three questions, each answered from the deployment rather than promised: does
    a declared path exist **on this machine**, which changes only take effect after
    an engine restart, and was ``auth/`` left to be filled by hand. The row list is
    what the page prints after an apply; a row whose path does not exist is
    ``warn``, because a migrated package names the **source** machine's
    directories — 边界「每台机器特有的路径导入时标黄提示」，不是静默照抄.
    """
    rows: list[dict] = []
    for name, raw in _declared_paths(doc):
        text = str(raw or "").strip()
        if not text:
            continue
        # A declared path is relative to **this deployment**, never to wherever the
        # process happens to run: measured (QA P1-1) ``paths.state_dir=only_here``
        # was reported missing while it sat right under the root. Same rule as
        # ``charters.repo_root`` (#191) and ``workbench_config_rules.resolve``.
        path = rules.resolve(text, root)
        exists = path.is_dir() if name.endswith("_dir") else path.exists()
        rows.append({"item": name, "value": text,
                     "state": "ok" if exists else "warn",
                     "note": "" if exists else "本机不存在：按新机器实际改"})
    auth = Path(root) / "auth"
    rows.append({"item": "auth/", "value": str(auth),
                 "state": "ok" if auth.is_dir() else "warn",
                 "note": "已存在" if auth.is_dir() else
                         "包内 auth 未落盘：检查导入时是否带了 auth 段"
                         "（本单已按裁决把 auth/ 全量放进导出包）"})
    restart = str(after.get("restart") or "") if after else ""
    rows.append({"item": "引擎重启", "value": restart or "改动后",
                 "state": "warn" if restart else "ok",
                 "note": "agent.json 与规则层都是启动时读：重启后生效" if restart
                         else "没有需要重启的改动"})
    return rows


def _declared_paths(doc: dict):
    """The path-shaped declarations a migration must check, in page order."""
    engine = (doc.get("engine") or {}) if isinstance(doc, dict) else {}
    paths = (doc.get("paths") or {}) if isinstance(doc, dict) else {}
    charter = (doc.get("charter") or {}) if isinstance(doc, dict) else {}
    yield "engine.workbench_root", engine.get("workbench_root") or engine.get("lwa_root")
    yield "paths.state_dir", paths.get("state_dir")
    yield "paths.trash_root", paths.get("trash_root")
    yield "charter.repo_root", charter.get("repo_root") or charter.get("supplement_root")
    yield "charter.project_root", charter.get("project_root")


def migration_after(root, operation: str) -> list[dict]:
    """The post-apply checklist, or ``[]`` for an operation that is not a move.

    ``[]`` rather than a row saying "nothing to check": only an import moves a
    deployment, and a caller that receives an empty list must be able to tell
    "not applicable" from "checked and clean" — which it can, because it is the
    operation name that decides this.
    """
    if operation not in ("config_import", "rules_import"):
        return []
    from . import workbench_config_write as writer

    try:
        doc = writer.read_document(Path(root) / "config" / "agent.json")
    except writer.WriteError:
        return []
    return migration_checklist(root, doc, {"restart": "restart"})


def attach_migration(evidence: dict, root, operation: str) -> None:
    """Put the checklist in ``evidence`` when ``operation`` moved a deployment.

    In place rather than returned: the caller already holds the answer it is
    building, and "only an import moves a deployment" is a fact this module owns.
    An empty list elsewhere would read as "checked, nothing needed".
    """
    rows = migration_after(root, operation)
    if rows:
        evidence["migration"] = rows


#: The user's list, in their order, with the operations that answer each item.
#: A list that is *checked* against the registries below, so an entry naming an
#: operation that no longer exists shows up as a gap rather than as coverage.
ITEMS = (
    ("工作台目录", ("project_add", "project_update", "project_remove")),
    ("角色规则", ("charter_repo_root_update", "charter_project_root_update",
                  "rules_import", "charter_layers_view")),
    ("本地时间", ("display_tz_update",)),
    ("端口常驻", ()),                      # read-only by design (P1), see below
    ("台账导入导出", ("ledger_import", "ledger_export")),
    ("配置导入导出", ("config_import", "config_export")),
    ("auth 目录与角色权限", ("role_update",)),
    ("项目配置", ("project_add", "project_update", "project_remove")),
    ("模型权限", ("model_update",)),
    ("项目×角色模型", ("model_update", "model_project_clear")),
    ("垃圾箱地址", ("trash_root_update",)),
    ("迁移检查单（导出/导入的可用性）", ("config_import", "config_export",
                                        "rules_import")),
)

#: Items the page covers **without** a write operation, and why that is coverage
#: rather than a gap. Named rather than folded into "no operation" so the table
#: can tell "read-only by design" from "missing".
READ_ONLY = {
    "端口常驻": "端口是只读行（P1）：改端口归 #156 与各单自身配置节，本页不写",
}

#: Known limits, each with where it is tracked. A table that only says "covered"
#: hides the one thing an operator will hit; these are the rows QA can check.
LIMITS = (
    # #180: the project layer exists now (#162 landed), so this row's old limit
    # 「模型表按角色全局分配，无项目维度」 stopped being true. What is still a
    # limit is the part the ruling keeps: workers run the rotation, and the
    # rotation is not project-scoped.
    ("项目×角色模型", "每个项目可覆盖任意角色；worker 走轮换，轮换不分项目（只读）"),
    ("auth 目录与角色权限", "auth/ 只显示清点，不回显内容；权限矩阵只读"),
)


def rows(operations, read_only_operations=()) -> list[dict]:
    """One row per item: its operations, whether each exists, and its status.

    ``operations`` is the planner table (``service.OPERATIONS``); an item whose
    operation is missing from it is ``gap`` — that is the failure mode this table
    exists to catch, and it must be visible as a row rather than a footnote.
    """
    known = set(operations) | set(read_only_operations)
    out = []
    for item, wanted in ITEMS:
        missing = [name for name in wanted if name not in known]
        if item in READ_ONLY:
            status, note = "read_only", READ_ONLY[item]
        elif missing:
            status, note = "gap", "缺操作：" + "、".join(missing)
        elif not wanted:
            status, note = "gap", "清单里没有对应操作"
        else:
            status, note = "covered", "、".join(wanted)
        for name, why in LIMITS:
            if name == item:
                note = f"{note}；{why}"
        out.append({"item": item, "operations": list(wanted),
                    "missing": missing, "status": status, "note": note})
    return out


def summary(table: list[dict]) -> dict:
    """Counts by status, so a delivery can quote numbers instead of adjectives."""
    counts: dict = {}
    for row in table:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"total": len(table), "gap": counts.get("gap", 0),
            "counts": counts}



__all__ = ["ITEMS", "LIMITS", "PREVIEW_NAMES", "READ_ONLY", "attach_migration",
           "charter_project_root_update", "charter_repo_root_update",
           "layer_view", "migration_after", "migration_checklist",
           "read_layers", "rows", "rules_export", "rules_import", "summary"]
