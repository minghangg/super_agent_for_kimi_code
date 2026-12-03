"""``preview`` / ``apply`` for every configuration write (#151 三条交互纪律).

Why this module exists
----------------------
:mod:`super_agent.workbench_config_ops` answers "what would change"; this module
answers "did it change", and it is the **only** place in the workbench that writes
a configuration file. Two disciplines from the issue are enforced here rather
than documented:

* **preview writes nothing.** Not "leaves the config alone" — nothing anywhere:
  the whole workbench tree is snapshotted as ``rel -> (mtime_ns, size)`` before
  and after, and a difference is a failed preview (判据 5). That is why the
  project table is read with ``json`` and the *pure* half of the allowlist
  (:func:`super_agent.allowlist.validate`) instead of ``allowlist.load``, whose
  reload refreshes ``allowlist.json.last-good``.
* **apply requires ``confirm: true``.** Anything else is refused with the reason
  before any byte is touched (判据 2), and the refusal names the missing field —
  a 400 that says only "bad request" teaches nobody.

Everything else is :mod:`super_agent.workbench_config_write`'s transaction: the
snapshot before the write, the staged swap, the byte comparison after, and the
rollback that puts the file back exactly (判据 3, 4).
"""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_config_charter as charters_ops
from . import workbench_config_diff as diff
from . import workbench_config_imports as imports_ops
from . import workbench_config_multiwrite as multiwrite
from . import workbench_config_ops as ops
from . import workbench_config_password as password_op
from . import workbench_config_plan as plan_base
from . import workbench_config_projects as projects
from . import workbench_config_write as writer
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
    "display_tz_update": ops.display_tz_update,
    "model_update": ops.model_update,
    "trash_root_update": ops.trash_root_update,
    "config_import": imports_ops.config_import,
    "ledger_import": imports_ops.ledger_import,
    "charter_repo_root_update": charters_ops.charter_repo_root_update,
    "charter_project_root_update": charters_ops.charter_project_root_update,
    "rules_import": charters_ops.rules_import,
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
}

#: Every operation a planner can build a plan for, listed or guarded |
#: ``OPERATIONS``. The route table asks **this**, so a guarded operation reaches
#: the handler without appearing in the page's form list.
PLANNERS = {**OPERATIONS, **GUARDED_OPERATIONS}

#: The body field an apply must carry. Spelled once so the refusal, the docs and
#: the test agree.
CONFIRM_KEY = "confirm"


def plan(root, doc: dict, operation: str, body: dict) -> dict:
    """Build one plan; never writes. Returns the op's plan with its diff filled.

    A plan is rebuilt on apply rather than stored between requests: a stored plan
    is a second copy of the document that can drift from the file, and the issue's
    remedy for drift is "re-preview", which this shape makes automatic.
    """
    planner = PLANNERS.get(str(operation or ""))
    if planner is None:
        return result("config_plan", ok=False, code="unknown_operation",
                      evidence={"operations": sorted(PLANNERS)},
                      errors=[f"没有这个写操作 {operation!r}；可用："
                              + "、".join(sorted(PLANNERS))])
    if not isinstance(body, dict):
        return result("config_plan", ok=False, code="body_invalid",
                      errors=["请求体应是 JSON 对象"])
    try:
        made = planner(root, doc, body)
    except writer.WriteError as exc:
        return result("config_plan", ok=False, code="operation_failed",
                      errors=[str(exc)])
    if not made.get("ok"):
        return result("config_plan", ok=False, code=made.get("code") or "refused",
                      evidence={"target": made.get("target"),
                                "restart": made.get("restart")},
                      errors=list(made.get("errors") or []))
    if made.get("rules_files") and not made.get("extra_files"):
        # A **rule-only** plan writes a directory, not one document: there is no
        # before/after document to diff, so its "what changes" is the file list
        # the planner validated and the count of files whose bytes move. A
        # package that also carries rules keeps its document diff -- that is
        # ``config_import``'s shape, and returning early here dropped the rules
        # (QA cid 7385400228 P0-4).
        made["path"] = made["target"]
        made["rows"] = []
        made["revision_before"] = ""
        made["revision_after"] = ""
        made["summary"] = (f"{len(made['rules_files'])} 个文件，"
                           f"{len(made.get('changed') or [])} 个内容有变化")
        return result("config_plan", evidence=_public(made), warnings=made["warnings"])
    target = _target_path(root, made["target"])
    made["path"] = str(target)
    current = ({}
               if made.get("append")
               else writer.read_document(target))
    made["rows"] = diff.between(current, made.get("document") or {})
    made["revision_before"] = _revision(current)
    made["revision_after"] = _revision(made.get("document") or {})
    made["summary"] = diff.describe(made["rows"])
    if made.get("append"):
        # An append has no before/after document to diff; its "what changes" is
        # the row count, which the planner already counted.
        made["summary"] = f"+{(made.get('evidence') or {}).get('appended', 0)} rows"
    return result("config_plan", evidence=_public(made), warnings=made["warnings"])

def preview(root, doc: dict, operation: str, body: dict) -> dict:
    """``plan`` plus the whole-tree proof that it wrote nothing (判据 5)."""
    before = plan_base.tree_state(root)
    made = plan(root, doc, operation, body)
    after = plan_base.tree_state(root)
    if before != after:
        changed = sorted(set(before) ^ set(after)) or \
            [rel for rel in before if before[rel] != after.get(rel)]
        return result("config_preview", ok=False, code="preview_wrote",
                      evidence={"changed": changed[:20]},
                      errors=["preview 改动了工作台目录（这是缺陷，不是配置问题）："
                              + "、".join(changed[:5])])
    made["operation"] = "config_preview"
    if made.get("ok"):
        made = _redact_preview(made)
    return made


def _redact_preview(made: dict) -> dict:
    """Hide a masked field's value in the **response**, keeping it in the plan.

    ``apply`` writes the document this plan carries, so the value must stay in
    it; what must not leave the process is the response body a browser or a
    screenshot sees. A copy of ``evidence`` is made rather than edited in place
    so the object the caller already holds keeps its own answer.
    """
    evidence = dict(made.get("evidence") or {})
    if "document" in evidence:
        evidence["document"] = _mask(evidence["document"])
    if evidence.get("rows"):
        evidence["rows"] = _mask_rows(evidence["rows"])
    return {**made, "evidence": evidence}


def apply(root, doc: dict, operation: str, body: dict) -> dict:
    """Execute the plan for ``operation``; ``body`` must carry ``confirm: true``.

    The order is the discipline: confirm first (nothing read, nothing written),
    then the plan, then the transaction. A plan that refuses never reaches a file.
    """
    if not isinstance(body, dict) or body.get(CONFIRM_KEY) is not True:
        return result("config_apply", ok=False, code="confirm_required",
                      errors=[(f"写操作必须在请求体里带 \"{CONFIRM_KEY}\": true；"
                               "只接受 JSON 布尔 true，不接受字符串")])
    made = plan(root, doc, operation, body)
    if not made.get("ok"):
        refusal = result("config_apply", ok=False, code=made["code"],
                         evidence=made.get("evidence") or {}, errors=made["errors"])
        return refusal
    body_plan = made["evidence"]
    if body_plan.get("rules_files") and not body_plan.get("extra_files"):
        # A layer is a directory, so the transaction is the multiwriter's: per-file
        # rollback would leave half a layer new.
        return multiwrite.apply_rules(root, body_plan,
                                      restart=plan_base.NEEDS_RESTART)
    target = Path(body_plan["path"])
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
                return result("config_apply", ok=False, code=made_batch["code"],
                              evidence={"target": body_plan["target"],
                                        "restart": restart},
                              errors=list(made_batch.get("errors") or []))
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
        return result("config_apply", ok=False, code="write_failed",
                      evidence={"target": body_plan["target"], "restart": restart},
                      errors=[str(exc)])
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
    if appending:
        evidence["appended"] = body_plan.get("appended", 0)
        evidence["duplicates"] = body_plan.get("duplicates", 0)
        warnings.append("台账只追加：原有行数不减（判据 11）")
    if restart != plan_base.IMMEDIATE:
        warnings.append("改动**需重启引擎**才生效（档 B）；当前进程仍按旧值运行")
    return result("config_apply", evidence=evidence, warnings=warnings,
                  operation_id=operation_id)


def _revision(document: dict) -> str:
    """The revision the document's bytes would have, computed without writing."""
    import hashlib

    return hashlib.sha256(writer.dumps(document)).hexdigest()[:12]


def _target_path(root, rel: str) -> Path:
    """The absolute path a plan's root-relative ``target`` names."""
    path = Path(rel)
    return path if path.is_absolute() else Path(root) / path


def _label(operation: str) -> str:
    """A file-name-safe label for the snapshot directory."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "-"
                   for ch in str(operation))[:40] or "config"


#: Fields whose value must never appear in a **response** (#176). A hash is not
#: the password, but a preview body that printed it would hand anyone who sees a
#: screenshot a value to attack offline. ``apply`` writes ``document``, which is
#: why the mask is applied by :func:`preview` to the response only and never in
#: :func:`_public`: masking the document there would write the mask.
MASKED_PATHS = ("workbench_ui.password_hash",)

#: What a masked value reads as.
MASK = "（已脱敏：只写哈希，不回显）"


def _mask(value):
    """``value`` with every masked dotted path replaced. A copy, never in place."""
    if not isinstance(value, dict):
        return value
    out = json.loads(json.dumps(value))
    for dotted in MASKED_PATHS:
        section, _, leaf = dotted.partition(".")
        node = out.get(section)
        if isinstance(node, dict) and leaf in node:
            node[leaf] = MASK
    return out


def _public(made: dict) -> dict:
    """The plan as one response body: the plan's fields plus the planner's own.

    The planner's evidence (``appended``, ``conflicts``, ``in_flight`` …) is
    **flattened beside** the plan's fields, never nested under a second
    ``evidence`` key: an apply reads the same object a preview printed, and a
    reader of the JSON should not have to know which half a fact came from.
    """
    body = {
        "target": made["target"],
        "path": made["path"],
        "restart": made["restart"],
        "rows": _mask_rows(made["rows"]),
        "summary": made["summary"],
        "revision_before": made["revision_before"],
        "revision_after": made["revision_after"],
        "document": made["document"],
        "append": bool(made.get("append")),
        "append_text": made.get("append_text") or "",
        "warnings": list(made.get("warnings") or []),
    }
    for key, value in (made.get("evidence") or {}).items():
        body.setdefault(key, value)
    return body


def _mask_rows(rows: list) -> list:
    """The diff rows with a masked field's before/after replaced.

    A row's ``after`` is the new hash and its ``before`` the old one; both are
    replaced, because 「改过密码」 is the fact an operator needs and the values are
    an offline attack surface.
    """
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("path") in MASKED_PATHS:
            out.append({**row, "before": MASK, "after": MASK})
        else:
            out.append(row)
    return out


def export(root, doc: dict, operation: str, body: dict) -> dict:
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

        return cfg_io.export(root, doc)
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
