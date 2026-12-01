"""Parsers and renderers for the three retention commands (#161).

Why this module exists
---------------------
``archive-scan`` / ``archive-apply`` live in :mod:`super_agent.cli_archive`, and
the retention pair is a different subject with a different risk: one command
only lists, the other deletes, and a third deletes backups. Keeping them beside
the read-only archive pair would put a destructive flag in the middle of a
module whose whole point is "no delete path here".

Exit codes follow the family so one habit covers every command:

* ``archive-scan --expired`` / ``backup-prune`` (listing form): 0 listed (even
  when empty), 1 refused (unreadable index or config), 2 nothing resolved;
* ``archive-prune`` / ``backup-prune --confirm``: 0 done, 1 refused or failed,
  2 bad arguments (a missing ``--confirm`` is a refusal, not a usage error:
  argparse accepts the command line, this layer says no).

The listing is separated from the deletion by the **name**, not by a flag on one
command: an operator copies ``archive_id``/package names out of the listing, and
that copy is the authorisation :func:`prune` re-checks. ``--all`` does not exist
on either side (§161 硬判据 3).
"""
from __future__ import annotations

import json
import sys


def cmd_archive_prune(args) -> int:
    """``archive-prune``: delete one listed batch, after ``--confirm``."""
    from . import workbench_service

    out = workbench_service.archive_prune(
        root=getattr(args, "root", None),
        archive_id=getattr(args, "batch", None),
        confirm=bool(getattr(args, "confirm", False)))
    return render_archive_prune(out, as_json=bool(getattr(args, "json", False)))


def cmd_backup_prune(args) -> int:
    """``backup-prune``: list candidates, or delete the named ones with ``--confirm``.

    One command, two calls, told apart by ``--confirm``: the listing is what an
    operator runs first, and making them two commands would let the names be
    typed from memory instead of copied from the output.
    """
    from . import workbench_service

    names = list(getattr(args, "package", None) or [])
    if getattr(args, "confirm", False):
        out = workbench_service.backup_prune(root=getattr(args, "root", None),
                                             names=names, confirm=True)
        return render_backup_prune(out, as_json=bool(getattr(args, "json", False)),
                                   deleting=True)
    if names:
        out = _refusal("backup_prune", "confirm_required",
                       "给了 --package 但没带 --confirm：列出用 python -m "
                       "super_agent.cli backup-prune，删除要 --confirm")
        return render_backup_prune(out, as_json=bool(getattr(args, "json", False)),
                                   deleting=True)
    out = workbench_service.backup_plan(root=getattr(args, "root", None))
    return render_backup_prune(out, as_json=bool(getattr(args, "json", False)),
                               deleting=False)


def _exit_code(out: dict) -> int:
    """0 success, 1 refused, 2 nothing resolved -- one rule for all three commands.

    ``root_missing`` is 2 here for the same reason ``cli_workbench`` and
    ``cli_archive`` give it 2: "there is no workbench" is a different answer from
    "the workbench refused", and a script that treats them alike retries the
    wrong one.
    """
    if out["ok"]:
        return 0
    return 2 if out["code"] == "root_missing" else 1


def render_archive_scan(out: dict, *, as_json: bool = False) -> int:
    """Print one expired-batch listing and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return _exit_code(out)
    for line in out["errors"]:
        print(f"scan: {line}", file=sys.stderr)
    if not out["ok"]:
        print(f"scan REFUSED {out['code']}", file=sys.stderr)
        return _exit_code(out)
    ev = out["evidence"]
    print(f"expired  root={ev['root']}  now={ev['now']}  "
          f"candidates={ev['count']} bytes={ev['bytes']}")
    print("  limits  " + " ".join(f"{name}={days}"
                                 for name, days in sorted(ev["limits"].items())))
    for row in ev["candidates"]:
        print(f"  - {row['archive_id']}  {row['policy']}={row['days']}d"
              f"（{row['source']}） expired={row['expired_at']}"
              f"  files={row['files']} bytes={row['bytes']}")
        print(f"    {row['target']}")
    if ev["candidates"]:
        print("  next: python -m super_agent.cli archive-prune --confirm "
              "--batch <archive_id>")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def render_archive_prune(out: dict, *, as_json: bool = False) -> int:
    """Print one prune result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return _exit_code(out)
    for line in out["errors"]:
        print(f"prune: {line}", file=sys.stderr)
    if not out["ok"]:
        print(f"prune REFUSED {out['code']}", file=sys.stderr)
        return _exit_code(out)
    ev = out["evidence"]
    print(f"prune ok  {ev['archive_id']}  deleted_at={ev['deleted_at']}")
    print(f"  target={ev['target']}  gone={ev['gone']}  "
          f"files={ev['files']} bytes={ev['bytes']}")
    print(f"  index={ev['index']}（deleted_at 已写，标记先于删除）")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def render_backup_prune(out: dict, *, as_json: bool = False,
                        deleting: bool = False) -> int:
    """Print one backup listing or deletion result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return _exit_code(out)
    for line in out["errors"]:
        print(f"backup-prune: {line}", file=sys.stderr)
    if not out["ok"]:
        print(f"backup-prune REFUSED {out['code']}", file=sys.stderr)
        return _exit_code(out)
    ev = out["evidence"]
    if deleting:
        print(f"backup-prune ok  deleted={len(ev['deleted'])} "
              f"freed={ev['freed_bytes']}B")
        for row in ev["deleted"]:
            print(f"  - {row['name']}  {row['created_at']}  {row['bytes']}B")
        if ev.get("total_bytes") is not None:
            print(f"  total now={ev['total_bytes']}B cap={ev['cap_bytes']}B")
    else:
        print(f"backups  dir={ev['backups_dir']}  total={ev['total_bytes']}B "
              f"cap={ev['cap_bytes']}B mode={ev['prune_mode']}")
        for row in ev["candidates"]:
            print(f"  - {row['name']}  {row['created_at']}  {row['bytes']}B")
        for row in ev["unverifiable"]:
            print(f"  ! {row['name']}  verify 未通过（{row['reason']}）：不进候选")
        if ev["candidates"]:
            print("  next: python -m super_agent.cli backup-prune --confirm "
                  "--package <名字>（可重复）")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def _refusal(operation: str, code: str, message: str) -> dict:
    from .workbench_result import result

    return result(operation, ok=False, code=code, errors=[message])


def register(sub, cli_options) -> None:
    """Register ``archive-prune`` and ``backup-prune`` on ``sub``.

    The parser lives beside the handler (the rule :mod:`cli_archive` follows):
    ``cli_parser`` owns the table, and one call per family keeps it from growing
    a block per issue (§3.1).

    The **listing** side is not a command of its own: #161 spells it
    ``archive-scan --expired``, so that flag is added in
    :func:`super_agent.cli_archive.register` where ``archive-scan`` already
    lives. One command that reads, one that deletes, and the delete never grows
    an ``--expired`` mode.
    """
    root_help = ("workbench directory (default: $SAFKC_WORKBENCH, "
                 "then the events.jsonl reverse inference)")

    p_apr = sub.add_parser(
        "archive-prune",
        help="delete one expired archive batch (needs --confirm; no --all)")
    cli_options.add_common(p_apr, suppress=True)
    p_apr.add_argument("--root", default=None, help=root_help)
    p_apr.add_argument("--batch", default=None,
                       help="archive_id from archive-scan --expired (required)")
    p_apr.add_argument("--confirm", action="store_true",
                       help="confirm the deletion of exactly this batch")
    p_apr.add_argument("--json", action="store_true", help="machine-readable result")
    p_apr.set_defaults(func=cmd_archive_prune)

    p_bpr = sub.add_parser(
        "backup-prune",
        help="list backup packages over the size cap, or delete the named ones")
    cli_options.add_common(p_bpr, suppress=True)
    p_bpr.add_argument("--root", default=None, help=root_help)
    p_bpr.add_argument("--package", action="append", default=None,
                       help="package name from the listing (repeatable)")
    p_bpr.add_argument("--confirm", action="store_true",
                       help="delete the named packages (no --all)")
    p_bpr.add_argument("--json", action="store_true", help="machine-readable result")
    p_bpr.set_defaults(func=cmd_backup_prune)
    return [p_apr, p_bpr]


__all__ = ["cmd_archive_prune", "cmd_backup_prune", "register",
           "render_archive_prune", "render_archive_scan", "render_backup_prune"]
