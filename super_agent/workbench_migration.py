"""The migration facade: ``migration_preview`` / ``migration_apply`` as one entry.

Why this module exists (里程碑 2b-1, 重设计 cid 7046538907 §3/§6)
---------------------------------------------------------------
§3 puts every operation in **one** service layer that the CLI and (milestone 4)
the page both call, so a page cannot confirm what a command would refuse. Keeping
the two migration halves inside :mod:`super_agent.workbench_service` would put a
writer that rolls back into the file that also lists directories, and 2a already
showed where that ends (295 of 300 lines with three subjects).

So the service delegates here and re-exports the two names — one import for
callers, one file that grows per migration feature. Selection and planning stay in
:mod:`workbench_migration_plan`; writing and rollback in
:mod:`workbench_migration_apply`. This module only decides what a call *means*.

Two refusals live here rather than in the halves, because they are about the
**call**, not about the work:

* a plan handed to ``apply`` that was not produced by ``preview`` — §6's flow is
  "preview, confirm, apply", and an apply that builds its own plan is a confirmation
  nobody saw;
* ``--remap`` pairs that do not parse — a silently-dropped pair leaves the plan
  reporting ``unresolved`` for a path the operator believes they mapped.
"""
from __future__ import annotations

from . import (
    workbench_migration_apply,
    workbench_migration_paths,
    workbench_migration_plan,
)
from .workbench_result import result


def migration_preview(package, target=None, *, remaps=None) -> dict:
    """What importing ``package`` into ``target`` would change. Reads only.

    ``remaps`` accepts the raw ``["OLD=NEW", ...]`` a command line carries; the
    table is built here so both callers parse it the same way.
    """
    try:
        table = workbench_migration_paths.remap_table(remaps)
    except ValueError as exc:
        return result("migration_preview", ok=False, code="bad_remap",
                      errors=[str(exc)])
    return workbench_migration_plan.preview(package, target, remaps=table)


def migration_apply(plan) -> dict:
    """Import a plan ``migration_preview`` returned, with backup and rollback.

    Two accepted shapes, one meaning. The CLI carries the whole **result** (that
    is what a script has after one command); a caller working in-process may pass
    the ``plan`` dict itself. Both resolve to the plan here rather than in
    :mod:`workbench_migration_apply`, so the writer never has to guess which
    shape it was handed — and the rewritten documents travel with the plan, which
    is what makes "wrote exactly what was previewed" checkable.
    """
    if isinstance(plan, dict) and isinstance(plan.get("plan"), dict):
        plan = plan["plan"]
    if not isinstance(plan, dict) or not plan.get("package") or not plan.get("target"):
        return result("migration_apply", ok=False, code="plan_required",
                      errors=[("migration_apply 要的是 migration_preview 返回的完整结果"
                               "（含 plan 摘要），不接受手工拼的计划")])
    return workbench_migration_apply.apply(plan)


__all__ = ["migration_apply", "migration_preview"]
