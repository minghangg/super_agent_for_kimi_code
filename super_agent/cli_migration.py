"""Rendering for ``migration-preview`` / ``migration-apply`` (#81 里程碑 2b-1).

Why this module exists
---------------------
``cli_workbench`` renders the read-only workbench commands and the backup pair; a
migration is a different subject with a different thing to show — not "what
resolved" but "what would change, and what will not be touched". Keeping it beside
the backup renderers would make one file the answer to two questions, and the
``doctor`` family already owns the first.

Exit codes, matching the backup pair so one habit covers the whole family:

* ``migration-preview``: 0 a plan, 1 refused (conflict, tampered package, an
  absolute path nobody mapped), 2 nothing resolved;
* ``migration-apply``: 0 imported, 1 refused or rolled back.

``--plan-json`` exists because the two commands are separate processes: a preview
writes the plan it computed, and apply reads **that** plan. A migration that
re-planned from arguments would be confirming something the operator never saw,
which §6 forbids — and the file is a local temp artifact, not a second source of
truth: it carries the digest that apply re-checks against a fresh preview.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def cmd_migration_preview(args) -> int:
    """``migration-preview``: what an import would change, and nothing else.

    The handler lives here rather than in ``cli`` because ``cli.py`` is a
    historical over-size file: the line rule says it must not grow, and adding two
    commands there is exactly the "just a few lines" pattern §3.1 exists to stop.
    ``cli`` keeps the dispatch table; this module owns the migration pair end to
    end (parse → call → render), which is also why nothing here reaches into the
    engine.

    ``--plan-out`` writes the plan **only on success**: a plan file from a refused
    preview would be a confirmation of a migration that cannot run.
    """
    from . import workbench_service

    out = workbench_service.migration_preview(
        getattr(args, "package", None), getattr(args, "target", None),
        remaps=getattr(args, "remap", None) or [])
    plan_out = getattr(args, "plan_out", None)
    if out["ok"] and plan_out:
        out["evidence"]["plan_file"] = write_plan(out, plan_out)
    return render_preview(out, as_json=bool(getattr(args, "json", False)))


def cmd_migration_apply(args) -> int:
    """``migration-apply``: import the plan a preview wrote, with backup and rollback."""
    from . import workbench_service
    from .workbench_result import result

    plan, reason = read_plan(getattr(args, "plan", None))
    if reason:
        out = result("migration_apply", ok=False, code="plan_required",
                     errors=[reason])
    else:
        out = workbench_service.migration_apply(plan)
    return render_apply(out, as_json=bool(getattr(args, "json", False)))


def render_preview(out: dict, *, as_json: bool = False) -> int:
    """Print one ``migration_preview`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"preview: {line}", file=sys.stderr)
    ev = out["evidence"]
    if not out["ok"]:
        for row in ev.get("conflicts") or []:
            print(f"  conflict {row['path']}: {row['reason']}", file=sys.stderr)
        for row in ev.get("unresolved") or []:
            print(f"  unresolved {row.get('file')}:{row['key']}={row['value']}",
                  file=sys.stderr)
        print(f"preview REFUSED {out['code']} errors={len(out['errors'])}",
              file=sys.stderr)
        return 1
    print(f"preview ok  {ev['package']} -> {ev['target']}")
    print(f"  files={ev['files']} directories={ev['directories']} "
          f"identical={len(ev['identical'])} rewritten={len(ev['rewritten_files'])}"
          f" plan={ev['plan']}")
    for row in ev.get("config_changes") or []:
        print(f"  ~ {row.get('file')}:{row['key']}: {row['before']} -> {row['after']}")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def render_apply(out: dict, *, as_json: bool = False) -> int:
    """Print one ``migration_apply`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"apply: {line}", file=sys.stderr)
    ev = out["evidence"]
    if not out["ok"]:
        print(f"apply FAILED {out['code']}", file=sys.stderr)
        if ev.get("rolled_back"):
            print(f"  已回滚：删除本次新建的 {len(ev['rolled_back'])} 项",
                  file=sys.stderr)
        if ev.get("backup"):
            print(f"  预导入备份：{ev['backup']}", file=sys.stderr)
        return 1
    print(f"apply ok  {ev['target']}")
    print(f"  moved={ev['moved']} directories={ev['directories']} "
          f"rewritten={len(ev['rewritten'])}")
    if ev.get("backup"):
        print(f"  backup={ev['backup']}（旧目录保留，未删除）")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def write_plan(out: dict, path) -> str:
    """Save a preview's plan for ``migration-apply --plan``; returns the path.

    Only the plan is written — never ``evidence``: the evidence carries the
    rewritten values, and a preview's job is to show them on a terminal, not to
    scatter private documents through a temp directory.
    """
    target = Path(str(path)).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out["plan"], ensure_ascii=False, indent=1) + "\n",
                      encoding="utf-8")
    return str(target)


def read_plan(path) -> tuple[dict, str]:
    """``(plan, "")`` or ``({}, reason)``. The reason names the file."""
    target = Path(str(path or ""))
    if not target.is_file():
        return {}, f"计划文件不存在：{target}（先跑 migration-preview --plan-out）"
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{target} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(doc, dict):
        return {}, f"{target} 顶层不是 JSON 对象"
    return doc, ""


__all__ = ["cmd_migration_apply", "cmd_migration_preview", "read_plan",
           "render_apply", "render_preview", "write_plan"]
