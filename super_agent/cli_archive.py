"""Rendering for ``archive-scan`` / ``archive-apply`` (#81 里程碑 2b-2).

Why this module exists
---------------------
``cli_workbench`` renders the read-only workbench commands and the backup pair;
``cli_migration`` renders the migration pair. An archive is a third subject with
a third thing to show — not "what resolved", not "what would change", but "what
is claimed, what would move, and what stayed" — and its output has a shape the
others do not: a list of blocked files with a reason each, because the operator's
next action is per file.

Exit codes, matching the family so one habit covers it:

* ``archive-scan``: 0 a plan, 1 refused (bad kind, an unreadable claim index),
  2 nothing resolved (no root);
* ``archive-apply``: 0 archived, 1 refused or failed.

``--plan-out`` / ``--plan`` mirror the migration pair for the same reason: the
two commands are separate processes, and an apply that re-scanned its own
arguments would be confirming something the operator never saw.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def cmd_archive_scan(args) -> int:
    """``archive-scan``: list candidates, or the expired batches with ``--expired``.

    ``--expired`` (#161) is a **different subject on the same command name**: not
    "what would archive" but "what has outlived its window". It is a flag rather
    than a fourth command because #161 names it that way, and reading is what
    ``archive-scan`` already means — the deletion is a separate command precisely
    so this one stays read-only.
    """
    from . import workbench_service

    if getattr(args, "expired", False):
        from .cli_retention import render_archive_scan

        out = workbench_service.archive_scan_expired(
            root=getattr(args, "root", None))
        return render_archive_scan(out, as_json=bool(getattr(args, "json", False)))
    out = workbench_service.archive_scan(
        getattr(args, "kind", None), root=getattr(args, "root", None),
        source=getattr(args, "source_dir", None))
    plan_out = getattr(args, "plan_out", None)
    if out["ok"] and plan_out and out.get("plan"):
        out["evidence"]["plan_file"] = write_plan(out["plan"], plan_out)
    return render_scan(out, as_json=bool(getattr(args, "json", False)))


def cmd_archive_apply(args) -> int:
    """``archive-apply``: archive the plan a scan wrote; no delete path anywhere."""
    from . import workbench_service
    from .workbench_result import result

    plan, reason = read_plan(getattr(args, "plan", None))
    if reason:
        out = result("archive_apply", ok=False, code="plan_required", errors=[reason])
    else:
        out = workbench_service.archive_apply(plan)
    return render_apply(out, as_json=bool(getattr(args, "json", False)))


def render_scan(out: dict, *, as_json: bool = False) -> int:
    """Print one ``archive_scan`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        if not out["ok"]:
            return 2 if out["code"] == "root_missing" else 1
        return 0
    for line in out["errors"]:
        print(f"scan: {line}", file=sys.stderr)
    if not out["ok"]:
        print(f"scan REFUSED {out['code']}", file=sys.stderr)
        return 2 if out["code"] == "root_missing" else 1
    ev = out["evidence"]
    print(f"scan {out['code']}  kind={ev['kind']}")
    print(f"  source={ev['source']}")
    print(f"  target={ev['target']}")
    print(f"  files={ev['counts']['files']} bytes={ev['counts']['bytes']} "
          f"blocked={ev['counts']['blocked']}")
    for row in ev.get("blocked") or []:
        print(f"  - blocked {row['path']}: {row['reason']}")
    plan = out.get("plan") or {}
    if plan.get("digest"):
        print(f"  plan={plan['digest']}（archive-apply --plan 用这个）")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def render_apply(out: dict, *, as_json: bool = False) -> int:
    """Print one ``archive_apply`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"apply: {line}", file=sys.stderr)
    ev = out["evidence"]
    if not out["ok"]:
        print(f"apply FAILED {out['code']}", file=sys.stderr)
        if ev.get("batch"):
            print(f"  批次目录：{ev['batch']}（未写索引，源文件未改动）",
                  file=sys.stderr)
        return 1
    print(f"apply ok  {ev['batch']}")
    print(f"  files={ev['files']} bytes={ev['bytes']} sha256={ev['sha256'][:23]}…")
    print(f"  snapshot={ev['snapshot']}")
    print(f"  index={ev['index']}")
    print(f"  retention={ev['retention']['policy']} "
          f"days={ev['retention']['days']}（只记录；到期清单见 archive-scan --expired）")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def write_plan(plan: dict, path) -> str:
    """Save a scan's plan for ``archive-apply --plan``; returns the path.

    Only the plan — never ``evidence``: the evidence repeats it, and a plan file
    is a local temp artifact whose value is its digest, not a second record.
    """
    target = Path(str(path)).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n",
                      encoding="utf-8")
    return str(target)


def read_plan(path) -> tuple[dict, str]:
    """``(plan, "")`` or ``({}, reason)``. The reason names the file."""
    target = Path(str(path or ""))
    if not target.is_file():
        return {}, f"计划文件不存在：{target}（先跑 archive-scan --plan-out）"
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{target} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(doc, dict):
        return {}, f"{target} 顶层不是 JSON 对象"
    return doc, ""


def register(sub, cli_options) -> None:
    """Register ``archive-scan`` / ``archive-apply`` on ``sub``.

    The parser for a command family lives beside its handlers, the same rule
    ``cli_archive`` already follows for rendering: this keeps the archive pair a
    closed unit (flags → call → render) and keeps ``cli_parser`` from growing by
    a block per milestone (§3.1). ``cli_parser`` still owns the table and calls
    this once.
    """
    p_asc = sub.add_parser(
        "archive-scan",
        help="list archive candidates for one kind (read-only, with hashes)")
    cli_options.add_common(p_asc, suppress=True)
    p_asc.add_argument("--kind", required=False, choices=["issues", "artifacts"],
                       help="issues (handoff/ -> archive/issues) or "
                            "artifacts (trash/ -> archive/artifacts)")
    p_asc.add_argument("--root", default=None,
                       help="workbench directory (default: $SAFKC_WORKBENCH, "
                            "then the events.jsonl reverse inference)")
    # ``--source`` is already the engine's none/fixture/live switch on every
    # command, so the archive one gets its own spelling rather than overloading it.
    p_asc.add_argument("--from", dest="source_dir", default=None,
                       help="override the source directory (default: the kind's "
                            "own live directory under the root)")
    p_asc.add_argument("--plan-out", default=None,
                       help="write the plan here for archive-apply --plan")
    p_asc.add_argument("--expired", action="store_true",
                       help="list archive batches past their retention window "
                            "instead of candidates (read-only; #161)")
    p_asc.add_argument("--json", action="store_true",
                       help="machine-readable result")
    p_asc.set_defaults(func=cmd_archive_scan)

    p_aap = sub.add_parser(
        "archive-apply",
        help="archive the files a scan listed: snapshot, copy, reconcile, index")
    cli_options.add_common(p_aap, suppress=True)
    p_aap.add_argument("--plan", default=None,
                       help="the plan file archive-scan wrote (required)")
    p_aap.add_argument("--json", action="store_true",
                       help="machine-readable result")
    p_aap.set_defaults(func=cmd_archive_apply)
    return [p_asc, p_aap]


__all__ = ["cmd_archive_apply", "cmd_archive_scan", "read_plan", "register",
           "render_apply", "render_scan", "write_plan"]
