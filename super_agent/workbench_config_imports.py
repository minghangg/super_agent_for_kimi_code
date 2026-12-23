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

from .workbench_config_plan import IMMEDIATE, plan, rel, rooted
from .workbench_config_projects import read_project_table

#: How many conflict rows an import's preview carries. The evidence is a diff, not
#: a ledger: a hundred rows buries the first one, which is the one to decide about.
CONFLICT_CAP = 40


def config_import(root, doc: dict, body: dict) -> dict:
    """C2: restore a config package (schema v3, legacy v2) via the shared planner."""
    from . import workbench_config_package_plan as package_plan

    return package_plan.config_import(root, doc, body)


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
