"""判据 3's coverage table: every configuration item, and who covers it (#179).

Why this module exists
----------------------
The issue's 判据 3 asks for a **table** — the twelve items of the user's
2026-11-29 list, each checked against what the workbench actually offers, with the
gap either filled here or named as another issue. QA cid 7385400228 P1-5 measured
that no such table existed in the delivery: the code covered the items, the table
did not, so "全覆盖" was an assertion rather than a result.

Generating it from the registries rather than typing it is the same rule the page
follows (``workbench_ui_config_page.OPERATION_LABELS`` is one table, not two): a
hand-written table drifts the first time an operation is renamed, and a drifted
coverage table is worse than none — it says "covered" about something that moved.

Nothing here writes and nothing here decides coverage: it reads
:data:`super_agent.workbench_ui_config_view.PORTS`, ``PATHS`` and the planner
tables, and states what it found.
"""
from __future__ import annotations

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


__all__ = ["ITEMS", "LIMITS", "READ_ONLY", "rows", "summary"]
