"""Execute one confirmed configuration write (transaction + evidence).

Split from :mod:`super_agent.workbench_config_service` when the maintenance lock
and signed-plan checks arrived: the service keeps the operation tables and the
preview/apply entry, and this module owns the write phase's ordering.
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_config_charter as charters_ops
from . import workbench_config_credential as credential_op
from . import workbench_config_multiwrite as multiwrite
from . import workbench_config_plan as plan_base
from . import workbench_config_response as response
from . import workbench_config_write as writer
from . import workbench_engine_config as engine_mod
from .workbench_result import result


def apply_core(root, doc: dict, operation: str, body: dict, *, engine=None):
    """Run the confirmed write; ``body`` already passed the confirm gate."""
    from . import workbench_config_service as service

    plan_input = dict(body) if isinstance(body, dict) else body
    if isinstance(plan_input, dict) and operation in (
            "config_import", "project_add", "project_update"):
        plan_input["_phase"] = "apply"
    made = service.plan(root, doc, operation, plan_input, engine=engine, _raw=True)
    if not made.get("ok"):
        return result("config_apply", ok=False, code=made["code"],
                      evidence=made.get("evidence") or {}, errors=made["errors"])
    body_plan = made["evidence"]
    if response.is_credential_plan(made):
        return credential_op.apply_plan(root, body_plan,
                                        restart=body_plan["restart"],
                                        warnings=list(made.get("warnings") or []))
    if body_plan.get("rules_files") and not body_plan.get("extra_files"):
        return multiwrite.apply_rules(root, body_plan,
                                      restart=plan_base.NEEDS_RESTART)
    target = Path(body_plan.get("abs_path") or body_plan["path"])
    restart = body_plan["restart"]
    warnings = list(made.get("warnings") or [])
    appending = bool(body_plan.get("append"))
    expected = (body_plan.get("append_text") or "").encode("utf-8") if appending \
        else writer.dumps(body_plan["document"])
    made_batch = None
    try:
        needs_batch = bool(body_plan.get("extra_files")
                           or body_plan.get("rules_files"))
        if not appending and needs_batch:
            made_batch = multiwrite.write_many(
                multiwrite.package_batch(body_plan), root=root,
                label=_label(operation))
            if not made_batch.get("ok"):
                errors = engine_mod.guard_errors(
                    made_batch.get("errors"), engine_mod.context(root, engine))
                errors.append(engine_mod.write_hint(root, operation, engine))
                return result("config_apply", ok=False, code=made_batch["code"],
                              evidence={"target": body_plan["target"],
                                        "restart": restart},
                              errors=errors)
            journal = None
        else:
            with writer.transaction(target, root=root,
                                    label=_label(operation)) as made_journal:
                if appending:
                    made_journal.append(expected)
                else:
                    made_journal.write(expected)
                journal = made_journal
    except writer.WriteError as exc:
        ctx = engine_mod.context(root, engine)
        return result("config_apply", ok=False, code="write_failed",
                      evidence={"target": body_plan["target"], "restart": restart},
                      errors=[engine_mod.redact_text(str(exc), ctx),
                              engine_mod.write_hint(root, operation, engine)])
    facts = multiwrite.batch_facts(made_batch or {"ok": True})
    batch_evidence = (made_batch.get("evidence") if made_batch else None) or {}
    warnings.extend(facts["warnings"])
    label = journal.snapshot_label() if journal is not None \
        else str(batch_evidence.get("snapshot") or "")
    operation_id = journal.operation_id if journal is not None \
        else str((made_batch or {}).get("operation_id") or "")
    if not appending and not writer.same_bytes(target, expected):
        return result("config_apply", ok=False, code="verify_failed",
                      evidence={"target": body_plan["target"], "snapshot": label},
                      errors=[(f"{body_plan['target']} 写入后字节与计划不符："
                               "以快照为准，请人工核对")])
    from . import workbench_root

    evidence = {
        "target": body_plan["target"],
        "path": body_plan["target"],
        "restart": restart,
        "revision_before": body_plan.get("revision_before", ""),
        "revision_after": workbench_root.revision(target),
        "rows": len(body_plan.get("rows") or []),
        "summary": body_plan.get("summary", ""),
        "snapshot": label,
        "diff": response.mask_rows(body_plan.get("rows") or []),
    }
    if facts["written"]:
        evidence["written"] = facts["written"]
    charters_ops.attach_migration(evidence, root, operation)
    if operation == "display_tz_update":
        from . import workbench_config_display

        evidence.update(workbench_config_display.after_apply(
            root, engine_mod.context(root, engine)))
    if appending:
        evidence["appended"] = body_plan.get("appended", 0)
        evidence["duplicates"] = body_plan.get("duplicates", 0)
        warnings.append("台账只追加：原有行数不减（判据 11）")
    if restart != plan_base.IMMEDIATE:
        warnings.append("改动**需重启引擎**才生效（档 B）；当前进程仍按旧值运行")
    evidence = response.sanitize_paths(
        evidence, body_plan.get("_redact_paths") or [], root=root)
    return result("config_apply", evidence=evidence, warnings=warnings,
                  operation_id=operation_id)


def _label(operation: str) -> str:
    """A file-name-safe label for the snapshot directory."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "-"
                   for ch in str(operation))[:40] or "config"


__all__ = ["apply_core"]
