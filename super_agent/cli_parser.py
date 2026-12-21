"""The argument parser: every command, every flag, one table (#81 里程碑 1).

Why this module exists (QA 7245728744 P1-4)
------------------------------------------
``cli.py`` owed a 5 % reduction and had gained three commands. The parser is the
honest thing to move: ~250 lines that build an ``argparse`` tree and touch no
engine, no store and no network. What stays in ``cli`` is the dispatch — which
command runs, and what the exit code means.

The command handlers are imported **inside** :func:`build_parser`. That keeps
this module importable without dragging in the engine (and its aiohttp session)
just to show ``--help``, and it keeps the direction one-way: ``cli`` imports this
module, never the other way round at import time.

The option groups and type validators live in :mod:`super_agent.cli_options`:
"which flags exist" is this table, "which commands share them" is that module.
"""
from __future__ import annotations

import argparse

from . import cli_closeout_options, cli_options
from . import needs as needs_mod
from .runloop import DEFAULT_MAX_FAILURES


def build_parser() -> argparse.ArgumentParser:
    from . import (
        cli,  # handlers live there; imported here to keep the direction one-way
        cli_archive,  # the archive pair: handlers live beside their renderers
        cli_migration,  # the migration pair: its handlers live beside its renderers
        cli_retention,  # #161: the two prune commands, beside their renderers
        cli_resume_index,  # #213: re-verify index.json under the engine lock
    )

    parser = argparse.ArgumentParser(prog="super_agent",
                                     description="Deterministic task engine (M0 skeleton)")
    cli_options.add_common(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_once = sub.add_parser("once", help="run exactly one round and exit")
    cli_options.add_common(p_once, suppress=True)
    cli_options.common_options(p_once)
    p_once.set_defaults(func=cli.cmd_once)

    p_run = sub.add_parser("run", help="run rounds until SIGINT/SIGTERM")
    cli_options.add_common(p_run, suppress=True)
    cli_options.common_options(p_run)
    p_run.add_argument("--interval", type=cli_options.positive_float, default=None,
                       help="seconds between rounds (default: github.poll_interval_s)")
    p_run.add_argument("--max-failures", type=cli_options.positive_int,
                       default=DEFAULT_MAX_FAILURES,
                       help="give up after N consecutive failed rounds "
                            f"(default {DEFAULT_MAX_FAILURES})")
    p_run.add_argument("--max-rounds", type=cli_options.non_negative_int, default=0,
                       help="stop after N rounds, 0 = run forever")
    p_run.set_defaults(func=cli.cmd_run)

    p_status = sub.add_parser("status", help="show only items that need a person")
    cli_options.add_common(p_status, suppress=True)
    p_status.add_argument("--outbox", action="store_true",
                          help="also list waiting_person/uncertain outbox "
                               "actions (default: index.json only)")
    p_status.add_argument("--all", action="store_true",
                          help="also list dismissed entries, with the audit "
                               "(resolved_at=/by/via comment/entries)")
    p_status.set_defaults(func=cli.cmd_status)

    p_doctor = sub.add_parser("doctor", help="check bus, source, cursor, assignments")
    cli_options.add_common(p_doctor, suppress=True)
    # ISS-101: a read-only view. Name the key and get that project's
    # environment document; it needs no bus and no source.
    p_doctor.add_argument("--project", default=None,
                          help="print one project's environment document "
                               "(file name = gh_projects.json key)")
    p_doctor.set_defaults(func=cli.cmd_doctor)

    p_init = sub.add_parser(
        "init", help="create a workbench skeleton in an empty directory")
    cli_options.add_common(p_init, suppress=True)
    p_init.add_argument("--root", default=None,
                        help="directory to build the skeleton in (required)")
    p_init.add_argument("--force", action="store_true",
                        help="rebuild over an existing config/agent.json")
    p_init.add_argument("--json", action="store_true",
                        help="machine-readable result")
    p_init.set_defaults(func=cli.cmd_init)

    p_inspect = sub.add_parser(
        "inspect", help="show what a workbench root resolves to (read-only)")
    cli_options.add_common(p_inspect, suppress=True)
    p_inspect.add_argument("--root", default=None,
                           help="workbench directory (default: $SAFKC_WORKBENCH, "
                                "then the events.jsonl reverse inference)")
    p_inspect.add_argument("--json", action="store_true",
                           help="machine-readable result (the shape the UI reads)")
    p_inspect.set_defaults(func=cli.cmd_inspect)

    p_backup = sub.add_parser(
        "backup", help="snapshot a workbench into a verifiable package")
    cli_options.add_common(p_backup, suppress=True)
    p_backup.add_argument("--root", default=None,
                          help="workbench directory (default: $SAFKC_WORKBENCH, "
                               "then the events.jsonl reverse inference)")
    p_backup.add_argument("--out", default=None,
                          help="where to write the package (default: <root>/backups)")
    # ``--mode`` is already the engine's observe/assist switch on every command,
    # so the backup one gets its own spelling rather than overloading it.
    p_backup.add_argument("--backup-mode", choices=["auto", "full", "config_only"],
                          default="auto",
                          help="auto (default) falls back to config_only while an "
                               "engine is live; full refuses instead")
    p_backup.add_argument("--json", action="store_true",
                          help="machine-readable result")
    p_backup.set_defaults(func=cli.cmd_backup)

    p_bverify = sub.add_parser(
        "backup-verify", help="check a backup package: structure, hashes, schema")
    cli_options.add_common(p_bverify, suppress=True)
    p_bverify.add_argument("--package", default=None, required=False,
                           help="the package directory a backup wrote")
    p_bverify.add_argument("--json", action="store_true",
                           help="machine-readable result")
    p_bverify.set_defaults(func=cli.cmd_backup_verify)

    p_mpv = sub.add_parser(
        "migration-preview",
        help="show what importing a backup package into a root would change")
    cli_options.add_common(p_mpv, suppress=True)
    p_mpv.add_argument("--package", default=None,
                       help="the package directory a backup wrote")
    p_mpv.add_argument("--target", default=None,
                       help="the workbench root the package would be imported into")
    p_mpv.add_argument("--remap", action="append", default=[],
                       metavar="OLD=NEW",
                       help="a path outside the source root and where it moved; "
                            "repeatable, required for every such value")
    p_mpv.add_argument("--plan-out", default=None,
                       help="write the plan here for migration-apply --plan")
    p_mpv.add_argument("--json", action="store_true",
                       help="machine-readable result")
    p_mpv.set_defaults(func=cli_migration.cmd_migration_preview)

    p_map = sub.add_parser(
        "migration-apply",
        help="import a previewed plan: backup, stage, reconcile, roll back on failure")
    cli_options.add_common(p_map, suppress=True)
    p_map.add_argument("--plan", default=None,
                       help="the plan file migration-preview wrote (required)")
    p_map.add_argument("--json", action="store_true",
                       help="machine-readable result")
    p_map.set_defaults(func=cli_migration.cmd_migration_apply)

    p_asc, p_aap = cli_archive.register(sub, cli_options)
    p_apr, p_bpr = cli_retention.register(sub, cli_options)

    # P2-3: export/restore is one command each way, so its parser lives beside
    # its handlers in ``migration`` rather than growing this table by a block.
    from . import migration as migration_cli

    migration_cli.register(sub, cli_options)

    p_unblock = sub.add_parser("unblock", help="move one blocked assignment back to working")
    cli_options.add_common(p_unblock, suppress=True)
    cli_options.index_options(p_unblock, suppress=True)
    p_unblock.add_argument("--id", required=True,
                           help="assignment id (asg_<issue>_<role>_<n>)")
    p_unblock.add_argument("--reason", default="",
                           help="why the block is over (recorded in the event)")
    p_unblock.set_defaults(func=cli.cmd_unblock)

    p_closeout = sub.add_parser(
        "closeout",
        help="end the rows of closed Issues now (one-off; the engine also does "
             "this every round)")
    cli_options.add_common(p_closeout, suppress=True)
    cli_options.index_options(p_closeout, suppress=True)
    p_closeout.add_argument("--thread", default="",
                            help="owner/name#12 (repeatable form: comma-separated); "
                                 "default = every closed thread still owing an ending")
    p_closeout.add_argument("--dry-run", action="store_true",
                            help="print what would end, write nothing")
    p_closeout.set_defaults(func=cli_closeout_options.cmd_closeout)

    p_resolve = sub.add_parser(
        "resolve", help="dismiss one needs_person entry (exit 2 = some keys not written)")
    cli_options.add_common(p_resolve, suppress=True)
    cli_options.index_options(p_resolve, suppress=True)
    p_resolve.add_argument("--issue", required=True,
                           help="owner/name#12, #12, or 12 (every key form is "
                                "resolved, legacy and qualified alike)")
    p_resolve.add_argument("--comment", type=int, required=True,
                           help="comment id of the needs_person entry")
    p_resolve.add_argument("--by", required=True,
                           help="who is dismissing it (recorded in the event)")
    p_resolve.add_argument("--comment-ref", type=int, default=None,
                           help="comment that carries the ruling (audit only)")
    p_resolve.add_argument("--state", choices=list(needs_mod.STATES),
                           default=needs_mod.RESOLVED,
                           help="resolved (a person decided, default) or "
                                "superseded (the premise is gone)")
    p_resolve.add_argument("--note", default="",
                           help="with --state superseded: what superseded it")
    p_resolve.set_defaults(func=cli.cmd_resolve)

    p_replay = sub.add_parser("replay", help="rebuild one issue's index entry")
    cli_options.add_common(p_replay, suppress=True)
    cli_options.index_options(p_replay, suppress=True)
    p_replay.add_argument("--issue", type=int, default=None,
                          help="issue number to rebuild (omit with --at/--sessions)")
    p_replay.add_argument("--at", default=None,
                          help="ISO instant: replay the session stream as of then "
                               "(implies the session view)")
    p_replay.add_argument("--sessions", action="store_true",
                          help="show the session view (sid -> role/issue/profile)")
    p_replay.set_defaults(func=cli.cmd_replay)

    p_resume = sub.add_parser(
        "resume-read", help="lift a read pause (the way back in after a hard cap)")
    cli_options.add_common(p_resume, suppress=True)
    cli_options.index_options(p_resume, suppress=True)
    p_resume.add_argument("--issue", required=True,
                          help="owner/name#12, #12, or 12 (every key form is lifted)")
    p_resume.add_argument("--by", required=True,
                          help="who is lifting the pause (recorded in the event)")
    p_resume.add_argument("--note", default="",
                          help="why the pause is over (recorded in the event)")
    p_resume.add_argument("--max-pages", type=int, default=None,
                          help="recorded only: the page budget the operator intends "
                               "to use next (the config value still decides)")
    p_resume.set_defaults(func=cli.cmd_resume_read)

    p_rindex = sub.add_parser(
        "resume-index",
        help="re-verify index.json under the engine lock and reopen write-back")
    cli_options.add_common(p_rindex, suppress=True)
    cli_options.index_options(p_rindex, suppress=True)
    p_rindex.set_defaults(func=cli_resume_index.run)

    p_rec = sub.add_parser("reconcile",
                          help="three-way session check: replay x sessions.json x live")
    cli_options.add_common(p_rec, suppress=True)
    p_rec.add_argument("--at", default=None, help="ISO instant for the replay side")
    p_rec.add_argument("--live-file", default=None,
                       help="saved `sess.py list` output instead of querying the server")
    p_rec.add_argument("--no-server", action="store_true",
                       help="skip the live side (then exit 2 = UNKNOWN, never ok)")
    p_rec.set_defaults(func=cli.cmd_reconcile)

    p_brief = sub.add_parser("brief", help="short recovery brief (six sections)")
    cli_options.add_common(p_brief, suppress=True)
    p_brief.add_argument("--for", dest="for_", choices=("supervisor", "pm"),
                         default="supervisor", help="audience (default supervisor)")
    p_brief.add_argument("--project", default=None,
                         help="project name (required with --for pm)")
    p_brief.add_argument("--max-lines", type=cli_options.positive_int, default=60,
                         help="line cap (default 60)")
    p_brief.add_argument("--max-bytes", type=cli_options.positive_int, default=8 * 1024,
                         help="byte cap (default 8192)")
    p_brief.add_argument("--preview-chars", type=cli_options.non_negative_int, default=120,
                         help="per-item text clip (default 120)")
    p_brief.add_argument("--lwa", "--workbench-root", dest="lwa", default=None,
                         help="workbench root (default: $SAFKC_WORKBENCH, then the "
                              "deprecated key; no directory-name guess)")
    p_brief.add_argument("--full", action="store_true",
                         help="no cap: every item, nothing dropped")
    p_brief.set_defaults(func=cli.cmd_brief)

    p_ctx = sub.add_parser("context", help="one issue card (no full comment bodies)")
    cli_options.add_common(p_ctx, suppress=True)
    p_ctx.add_argument("--issue", required=True,
                       help="owner/name#12, #12, or 12 (with github.repo configured)")
    p_ctx.add_argument("--fixture", default=None,
                       help="read the issue from a fixture file instead of GitHub")
    p_ctx.add_argument("--preview-chars", type=cli_options.non_negative_int, default=120,
                       help="per-comment clip (default 120)")
    p_ctx.set_defaults(func=cli.cmd_context)

    p_rep = sub.add_parser("reporter", help="read-only first screen: what needs me")
    cli_options.add_common(p_rep, suppress=True)
    p_rep.add_argument("--out", default=None,
                       help="write the page to this path (default: stdout)")
    p_rep.add_argument("--no-quotes", action="store_true",
                       help="never construct a source; every row says why its "
                            "quote is unavailable")
    p_rep.add_argument("--fixture", default=None,
                       help="read comment bodies from a fixture file instead of "
                            "GitHub (same shape as context --fixture)")
    p_rep.set_defaults(func=cli.cmd_reporter)

    # ISS-100 D2: `recycle` per-command flags live in `recycle.main` only
    # (REMAINDER here); `cli.py` does not repeat them.
    p_recycle = sub.add_parser("recycle",
                               help="stop/archive/retire/status one session (no delete)")
    p_recycle.add_argument("rest", nargs=argparse.REMAINDER)
    p_recycle.set_defaults(func=cli.cmd_recycle)

    for sub_parser in (p_once, p_run, p_status, p_doctor, p_init, p_inspect,
                       p_backup, p_bverify, p_mpv, p_map, p_asc, p_aap,
                       p_apr, p_bpr,
                       p_unblock, p_resolve,
                       p_replay, p_resume, p_rec, p_brief, p_ctx, p_rep):
        sub_parser.set_defaults(_has_common=True)

    return parser




__all__ = ["build_parser"]
