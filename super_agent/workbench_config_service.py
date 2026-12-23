"""``preview`` / ``apply`` for every configuration write (#151): preview writes
nothing; apply requires ``confirm: true`` and one transactional write.
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_config_charter as charters_ops
from . import workbench_config_credential as credential_op
from . import workbench_config_diff as diff
from . import workbench_config_display as display_ops
from . import workbench_config_imports as imports_ops
from . import workbench_config_models as models
from . import workbench_config_multiwrite as multiwrite
from . import workbench_config_ops as ops
from . import workbench_config_password as password_op
from . import workbench_config_plan as plan_base
from . import workbench_config_projects as projects
from . import workbench_config_response as response
from . import workbench_config_write as writer
from . import workbench_engine_config as engine_mod
from . import workbench_ui_legacy as legacy_ops
from . import workbench_external_proof as external_proof
from .workbench_result import result

#: Every write operation the page answers, and the planner that builds its plan.
#: One table, so the preview route and the apply route cannot disagree about what
#: exists — the same rule the page registry follows (#150).
#:
#: The planners live in two modules (the project table's three have their own,
#: :mod:`super_agent.workbench_config_projects`); the table is here because it is
#: the **list**, and a list split across files is a list nobody can count.
OPERATIONS = {
    "project_add": projects.project_add,
    "project_remove": projects.project_remove,
    "project_update": projects.project_update,
    "role_update": ops.role_update,
    "display_tz_update": display_ops.display_tz_update,
    # #180: the model table gained a project layer, so its two operations live
    # beside the reader that shows all three layers.
    "model_update": models.model_update,
    "model_project_clear": models.model_project_clear,
    "trash_root_update": ops.trash_root_update,
    "config_import": imports_ops.config_import,
    "ledger_import": imports_ops.ledger_import,
    "charter_repo_root_update": charters_ops.charter_repo_root_update,
    "charter_project_root_update": charters_ops.charter_project_root_update,
    "rules_import": charters_ops.rules_import,
    "legacy_ui_keys_migrate": legacy_ops.migrate_plan,
}

#: Operations that **produce text** instead of changing a file. They still go
#: through preview (which is where the text is built and the bad lines are
#: counted) but an apply would be a second, identical export — so it is refused
#: with the reason rather than silently repeating a read.
READ_ONLY_OPERATIONS = ("ledger_export", "config_export", "charter_layers_view")

#: Operations that are route-visible but **not listed on the configuration page**
#: (#176). The split is the point: ``password_set`` takes a credential, and the
#: page that renders the whole redacted configuration is the last place a
#: credential field belongs — a page test pins that rule
#: (``tests/test_iss151_config_page.py``, 「no form carries a credential field」).
#: Everything else is shared: the same route table, the same CSRF gate, the same
#: preview/confirm/rollback transaction.
GUARDED_OPERATIONS = {
    "password_set": password_op.password_set,
    # #182: a project credential is a value, so it takes the same off-page route
    # as the password. The page lists no field for it; the route, the CSRF gate
    # and the snapshot transaction are the same ones every write uses.
    "project_credential_set": credential_op.project_credential_set,
    "project_credential_clear": credential_op.project_credential_clear,
}

#: Every operation a planner can build a plan for, listed or guarded |
#: ``OPERATIONS``. The route table asks **this**, so a guarded operation reaches
#: the handler without appearing in the page's form list.
PLANNERS = {**OPERATIONS, **GUARDED_OPERATIONS}

#: The body field an apply must carry. Spelled once so the refusal, the docs and
#: the test agree.
CONFIRM_KEY = "confirm"


def plan(root, doc: dict, operation: str, body: dict, *, engine=None,
         _raw: bool = False) -> dict:
    """Build one plan; never writes. Public callers get labels, not abs paths."""
    planner = PLANNERS.get(str(operation or ""))
    if planner is None:
        return result("config_plan", ok=False, code="unknown_operation",
                      evidence={"operations": sorted(PLANNERS)},
                      errors=[f"没有这个写操作 {operation!r}；可用："
                              + "、".join(sorted(PLANNERS))])
    if not isinstance(body, dict):
        return result("config_plan", ok=False, code="body_invalid",
                      errors=["请求体应是 JSON 对象"])
    ctx = engine_mod.context(root, engine)
    try:
        with engine_mod.use(ctx):
            made = planner(root, doc, body)
    except writer.WriteError as exc:
        return result("config_plan", ok=False, code="operation_failed",
                      errors=[str(exc)])
    if not made.get("ok"):
        evidence = {"target": made.get("target"), "restart": made.get("restart"),
                    **(made.get("evidence") or {})}
        return result("config_plan", ok=False, code=made.get("code") or "refused",
                      evidence=evidence,
                      errors=engine_mod.guard_errors(made.get("errors"), ctx))
    if _is_credential_plan(made):
        out = credential_op.plan_body(root, made)
        if not _raw and out.get("ok"):
            out["evidence"] = response.safe_body(out.get("evidence") or {})
        return out
    if made.get("rules_files") and not made.get("extra_files"):
        made["path"] = made["target"]
        made["rows"] = []
        made["revision_before"] = ""
        made["revision_after"] = ""
        made["summary"] = (f"{len(made['rules_files'])} 个文件，"
                           f"{len(made.get('changed') or [])} 个内容有变化")
        evidence = _public(made)
        return result("config_plan",
                      evidence=evidence if _raw else response.safe_body(evidence),
                      warnings=made["warnings"])
    target_label = made["target"]
    abs_target = Path(made.get("abs_target")
                      or engine_mod.resolve_target(root, target_label, ctx))
    made["abs_path"] = str(abs_target)
    made["path"] = str(abs_target)
    current = ({} if made.get("append")
               else writer.read_document(abs_target))
    made["rows"] = diff.between(current, made.get("document") or {})
    engine_target = target_label in (ctx.get("label"), engine_mod.DEFAULT_LABEL,
                                     engine_mod.EXTERNAL_LABEL)
    from . import workbench_root
    raw = workbench_root.revision(abs_target) if abs_target.is_file() else ""
    made["revision_before"] = raw or ("" if engine_target else _revision(current))
    made["revision_after"] = _revision(made.get("document") or {})
    made["summary"] = diff.describe(made["rows"])
    if made.get("append"):
        made["summary"] = f"+{(made.get('evidence') or {}).get('appended', 0)} rows"
    evidence = _public(made)
    evidence["abs_path"] = str(abs_target)
    if not _raw:
        evidence = response.sanitize_paths(
            evidence, (made.get("evidence") or {}).get("_redact_paths") or [],
            root=root)
    return result("config_plan",
                  evidence=evidence if _raw else response.safe_body(evidence),
                  warnings=made["warnings"])


def preview(root, doc: dict, operation: str, body: dict, *, engine=None) -> dict:
    """``plan`` plus the zero-write proof (root tree + external metadata)."""
    ctx = engine_mod.context(root, engine)
    ext_path = str(ctx.get("abs_path") or "")
    external = bool(ext_path) and not external_proof.within_root(root, ext_path) \
        and operation in ("display_tz_update", "legacy_ui_keys_migrate")
    before = plan_base.tree_state(root)
    ext_before = external_proof.snapshot(ext_path) if external else None
    made = plan(root, doc, operation, body, engine=ctx, _raw=True)
    after = plan_base.tree_state(root)
    ext_after = external_proof.snapshot(ext_path) if external else None
    if before != after:
        changed = sorted(set(before) ^ set(after)) or \
            [rel for rel in before if before[rel] != after.get(rel)]
        return result("config_preview", ok=False, code="preview_wrote",
                      evidence={"changed": changed[:20]},
                      errors=["preview 改动了工作台目录（这是缺陷，不是配置问题）："
                              + "、".join(changed[:5])])
    if external and external_proof.changed(ext_before, ext_after):
        return result("config_preview", ok=False, code="preview_wrote",
                      evidence={"changed": [ctx.get("label") or "engine"]},
                      errors=["preview 改动了外部 engine 配置文件（这是缺陷）："
                              + str(ctx.get("label") or "engine")])
    made["operation"] = "config_preview"
    if made.get("errors"):
        made["errors"] = engine_mod.guard_errors(made.get("errors"), ctx)
    if made.get("ok"):
        made["evidence"] = response.sanitize_paths(
            made["evidence"],
            (made["evidence"] or {}).get("_redact_paths") or [], root=root)
        made["evidence"] = response.safe_body(made["evidence"])
        made = _redact_preview(made)
    if _is_credential_plan(made):
        made = _strip_credential_bytes(made)
    return made


def apply(root, doc: dict, operation: str, body: dict, *, engine=None) -> dict:
    """Execute the plan for ``operation``; ``body`` must carry ``confirm: true``.

    The order is the discipline: confirm first (nothing read, nothing written),
    then the plan, then the transaction. A plan that refuses never reaches a file.
    """
    if not isinstance(body, dict) or body.get(CONFIRM_KEY) is not True:
        return result("config_apply", ok=False, code="confirm_required",
                      errors=[(f"写操作必须在请求体里带 \"{CONFIRM_KEY}\": true；"
                               "只接受 JSON 布尔 true，不接受字符串")])
    plan_input = dict(body) if isinstance(body, dict) else body
    if operation == "config_import" and isinstance(plan_input, dict):
        plan_input["_phase"] = "apply"
    made = plan(root, doc, operation, plan_input, engine=engine, _raw=True)
    if not made.get("ok"):
        refusal = result("config_apply", ok=False, code=made["code"],
                         evidence=made.get("evidence") or {}, errors=made["errors"])
        return refusal
    body_plan = made["evidence"]
    if _is_credential_plan(made):
        return credential_op.apply_plan(root, body_plan,
                                        restart=body_plan["restart"],
                                        warnings=list(made.get("warnings") or []))
    if body_plan.get("rules_files") and not body_plan.get("extra_files"):
        # A layer is a directory, so the transaction is the multiwriter's: per-file
        # rollback would leave half a layer new.
        return multiwrite.apply_rules(root, body_plan,
                                      restart=plan_base.NEEDS_RESTART)
    target = Path(body_plan.get("abs_path") or body_plan["path"])
    restart = body_plan["restart"]
    warnings = list(made.get("warnings") or [])
    appending = bool(body_plan.get("append"))
    # An append never rewrites: the caller hands the exact bytes the exporter
    # produced, and a read-modify-write of a JSONL file is how an append-only
    # record loses the rows it was asked to keep.
    expected = (body_plan.get("append_text") or "").encode("utf-8") if appending \
        else writer.dumps(body_plan["document"])
    made_batch = None
    try:
        needs_batch = bool(body_plan.get("extra_files")
                           or body_plan.get("rules_files"))
        if not appending and needs_batch:
            # #179 第 3 项: a package carries several files. Writing only the one
            # whose diff was rendered is what 「导入配置包」 used to do; the batch is
            # preflighted first, so a package with one unwritable home writes none.
            made_batch = multiwrite.write_many(
                multiwrite.package_batch(body_plan), root=root,
                label=_label(operation))
            if not made_batch.get("ok"):
                errors = engine_mod.guard_errors(made_batch.get("errors"),
                                       engine_mod.context(root, engine))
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
    label = journal.snapshot_label() if journal is not None         else str(batch_evidence.get("snapshot") or "")
    operation_id = journal.operation_id if journal is not None         else str((made_batch or {}).get("operation_id") or "")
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
        # The diff rides in the answer so a caller sees what it changed; a
        # masked field's before/after are replaced here, because an apply's
        # response is read and screenshotted too (#176).
        "diff": _mask_rows(body_plan.get("rows") or []),
    }
    if facts["written"]:
        evidence["written"] = facts["written"]
    # #179 第 4 项: the post-move checklist, when this operation was a move.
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


def _revision(document: dict) -> str:
    """The revision the document's bytes would have, computed without writing."""
    import hashlib

    return hashlib.sha256(writer.dumps(document)).hexdigest()[:12]


def _label(operation: str) -> str:
    """A file-name-safe label for the snapshot directory."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "-"
                   for ch in str(operation))[:40] or "config"


#: The response shaping moved to :mod:`super_agent.workbench_config_response`
#: (#182): masking and flattening are one subject — "what a browser may see" — and
#: they were the largest of the three subjects this module had grown.
MASK = response.MASK
MASKED_PATHS = response.MASKED_PATHS

_public = response.public
_mask_rows = response.mask_rows
_redact_preview = response.redact_preview
_strip_credential_bytes = response.strip_credential_bytes
_is_credential_plan = response.is_credential_plan


def export(root, doc: dict, operation: str, body: dict, *, engine=None) -> dict:
    """C1/G1: build an export's text. Reads only — no preview/apply pair.

    An export is a read whose result is a file the operator saves; there is
    nothing to confirm and nothing to roll back. It still reports what it skipped:
    the ledger's undecodable line (判据 10) and the config's dropped pointers.
    """
    if operation == "ledger_export":
        from . import workbench_ledger_io as ledger_io
        from . import workbench_ui_config as ui_config

        path = ui_config.runtime_file(root, doc, _config_path(root), ledger_io.LEDGER_NAME)
        if path is None:
            return result("ledger_export", ok=False, code="ledger_missing",
                          errors=[f"找不到 {ledger_io.LEDGER_NAME}"])
        return ledger_io.export(path, repo=str(body.get("repo") or ""),
                               since=str(body.get("since") or ""),
                               until=str(body.get("until") or ""))
    if operation == "config_export":
        from . import workbench_config_io as cfg_io

        with engine_mod.use(engine_mod.context(root, engine)):
            return cfg_io.export(
                root, doc,
                include_sensitive=(isinstance(body, dict)
                                   and body.get("include_sensitive") is True))
    if operation == "charter_layers_view":
        from . import workbench_config_charter as charter_ops

        return charter_ops.read_layers(root, doc)
    return result("config_export", ok=False, code="unknown_operation",
                  errors=[f"没有这个导出操作 {operation!r}"])


def _config_path(root) -> Path:
    return Path(root) / "config" / "agent.json"


#: Re-exported: the tests and the preview proof name it through this module.
tree_state = plan_base.tree_state

__all__ = ["CONFIRM_KEY", "GUARDED_OPERATIONS", "OPERATIONS", "PLANNERS",
           "READ_ONLY_OPERATIONS", "apply", "export", "plan", "preview",
           "tree_state"]


if __name__ == "__main__":
    print("workbench_config_service 没有 CLI；请用 "
          "python -m super_agent.workbench_config_cli preview|apply|export",
          file=__import__("sys").stderr)
    raise SystemExit(2)
