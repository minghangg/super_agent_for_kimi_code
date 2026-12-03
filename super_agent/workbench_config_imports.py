"""The two whole-file imports: a config document, and the ledger (#151 C/G).

Why this module exists
----------------------
Split out of :mod:`super_agent.workbench_config_ops` by #179, which added four
rule-layer operations to a file that was already over the 300-logic-line target.
The split follows the subject that was already written in its docstring: the
single-field writes there refuse per value, and these two **merge a body into a
file** — so their failures are cross-file, and their plans carry text or a merged
document rather than one field's new value.

The conflict cap lives here because only these two read it; the single-field
operations never produce a row list.
"""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_config_plan import IMMEDIATE, NEEDS_RESTART, plan, rel, rooted
from .workbench_config_projects import read_project_table

#: How many conflict rows an import's preview carries. The evidence is a diff, not
#: a ledger: a hundred rows buries the first one, which is the one to decide about.
CONFLICT_CAP = 40


def config_import(root, doc: dict, body: dict) -> dict:
    """C2: merge an exported document into a config file, with conflicts shown.

    The plan carries the **merged** document and the conflict rows, so preview is
    "here is the file after the import and here is what disagrees" and apply is
    the same plan written through the transaction. ``auth/`` is refused by
    :func:`super_agent.workbench_config_io.prepare_import` before this runs.
    """
    from . import workbench_config_io as cfg_io
    from . import workbench_config_write as writer

    prepared = cfg_io.prepare_import(root, body)
    if not prepared.get("ok"):
        return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                    code=prepared["code"], errors=prepared["errors"])
    files = body.get("files") or {}
    target_rel = "config/agent.json" if "config/agent.json" in files \
        else next(iter(sorted(files)))
    incoming = files[target_rel]
    path = rooted(root, target_rel)
    try:
        current = writer.read_document(path)
    except writer.WriteError as exc:
        return plan(target=target_rel, document={}, restart=NEEDS_RESTART,
                    code="target_unreadable", errors=[str(exc)])
    merged = cfg_io.merge(current, incoming)
    if target_rel == "config/agent.json":
        _, problem = writer.validate_document(merged)
        if problem:
            return plan(target=target_rel, document=current, restart=NEEDS_RESTART,
                        code="invalid_document", errors=[f"导入后未通过校验：{problem}"])
    conflicts = cfg_io.conflicts(current, incoming)
    warnings = [(f"导入覆盖 {len(conflicts)} 个字段（冲突项见 evidence.conflicts）；"
                 "未在导入文件里的字段保持原值")]
    if target_rel == "config/agent.json":
        warnings.append("agent.json 改动需重启引擎才生效（档 B）")
    primary = plan(target=target_rel, document=merged, restart=NEEDS_RESTART,
                   warnings=warnings,
                   extra={"conflicts": conflicts[:CONFLICT_CAP],
                          "conflict_count": len(conflicts), "file": target_rel})
    return _with_rest(primary, root, files, covered=target_rel)


def _with_rest(made: dict, root, files: dict, *, covered: str) -> dict:
    """Attach every **other** file of the package as a second write.

    The first version imported exactly one file: a package carries ``agent.json``
    and the project table, so 「导入配置包」 wrote half of it and reported success
    (#179 第 3 项). The primary file keeps the per-field diff the service knows how
    to render; the rest are written whole through the multi-file transaction,
    which preflights all of them before the first byte moves.

    A file the package names but this deployment does not have is **created** —
    that is what migrating to a new machine means — and the label is kept
    root-relative so the response carries no absolute path.
    """
    from . import workbench_config_io as cfg_io
    from . import workbench_config_projects as projects

    rest = []
    for name in sorted(set(files) - {covered}):
        label = projects.rel(root, Path(root) / name)
        rest.append({"rel": label or name, "path": str(Path(root) / name),
                     "text": json.dumps(cfg_io.merge({}, files[name]),
                                        ensure_ascii=False, indent=2,
                                        sort_keys=True) + "\n"})
    if rest:
        made["evidence"]["extra_files"] = rest
        made["warnings"].append(
            f"导入还会写另外 {len(rest)} 个文件：" + "、".join(f["rel"] for f in rest))
    return made


def ledger_import(root, doc: dict, body: dict) -> dict:
    """G2: append the matching rows of an exported ledger; never rewrite it.

    The plan carries the text to append rather than a JSON document: the ledger
    is JSONL, so a planner that produced a dict would force the caller to
    re-encode it and lose the exact bytes the export wrote. ``append`` marks that
    for the service, which picks the append path instead of the replace path.
    """
    from . import workbench_ledger_io as ledger_io
    from . import workbench_ui_config as ui_config

    config_path = rooted(root, "config/agent.json")
    path = ui_config.runtime_file(root, doc, config_path, ledger_io.LEDGER_NAME)
    if path is None:
        # No ledger yet: the import creates it. An append to a file that does not
        # exist is a normal first import, and refusing it would force the operator
        # to touch the file by hand — which is how a row bypasses the checks.
        candidates = ui_config.runtime_dirs(root, doc, config_path)
        path = Path(candidates[0]) / ledger_io.LEDGER_NAME if candidates else \
            rooted(root, "data/" + ledger_io.LEDGER_NAME)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return plan(target=rel(root, path), document={}, restart=IMMEDIATE,
                    code="text_required", errors=["ledger_import 需要 text（JSONL 正文）"])
    repo = str(body.get("repo") or "").strip()
    made = ledger_io.import_rows(path, text, repo=repo,
                                known=_known_repos(root, doc))
    if not made.get("ok"):
        return plan(target=rel(root, path), document={}, restart=IMMEDIATE,
                    code=made["code"], errors=made["errors"])
    evidence = dict(made["evidence"])
    evidence.update({"append": True, "path": str(path),
                     "repo": repo, "known": sorted(_known_repos(root, doc))})
    out = plan(target=rel(root, path), document={}, restart=IMMEDIATE,
               warnings=made["warnings"], extra=evidence)
    out["append_text"] = made["text"]
    out["append"] = True
    return out


def _known_repos(root, doc: dict) -> set:
    """Every repository this deployment lists — the allowlist's ``repo`` values."""
    try:
        table = read_project_table(root, doc)
    except (OSError, ValueError):
        return set()
    out = set()
    for entry in (table.get("projects") or {}).values():
        if isinstance(entry, dict) and str(entry.get("repo") or "").strip():
            out.add(str(entry["repo"]).strip().lower())
    return out


__all__ = ["CONFLICT_CAP", "config_import", "ledger_import"]
