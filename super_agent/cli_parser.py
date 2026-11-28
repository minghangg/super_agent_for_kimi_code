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

``NONE_TEXT``/``SESSION_APIS`` and the validators live here because they are
parser facts, not command behaviour.
"""
from __future__ import annotations

import argparse

from . import config as config_mod
from . import needs as needs_mod
from .runloop import DEFAULT_MAX_FAILURES

#: Choices for ``--session-api``: ``real`` (production) or ``none`` (isolated).
SESSION_APIS = ("real", "none")


def _index_options(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    """``--accept-empty-index``: the explicit answer to :class:`IndexRefused`.

    置位此开关表示接受索引为空并继续。注意：release_frames 在事件日志里没有任何证据可重建，走到这一步它永久丢失；人工恢复后，此前已发的 release 会重投一次。

    A flag, never a setting, for the same reason as ``--allow-empty-cursor``:
    a default would quietly re-enable the silent empty write-back. ``suppress``
    stops a subparser's default from clobbering a value given before it.
    """
    parser.add_argument(
        "--accept-empty-index", action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="write the index back anyway when index.json cannot be read. "
             "置位此开关表示接受索引为空并继续。注意：release_frames 在事件日志里"
             "没有任何证据可重建，走到这一步它永久丢失；人工恢复后，此前已发的 "
             "release 会重投一次。")


def _common_options(parser: argparse.ArgumentParser) -> None:
    """Flags shared by the commands that can start a round.

    ``--allow-empty-cursor`` is the explicit "re-scan every comment" answer to
    the refusal in :class:`super_agent.store.CursorRefused`. It is a flag on
    the round-running commands, never a setting: a default would quietly
    re-enable the silent full re-scan the guard exists to stop.
    """
    parser.add_argument("--allow-empty-cursor", action="store_true",
                        help="run even when cursor.json cannot be trusted, "
                             "accepting a full re-scan of every comment")
    _index_options(parser)



def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return value


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def _non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return value


def _non_empty_text(text: str) -> str:
    value = str(text).strip()
    if not value:
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """Shared options. On subcommands they use SUPPRESS so they do not clobber
    a value given before the subcommand (``--mode`` works on either side)."""
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--config", default=default, help="path to a JSON config file")
    parser.add_argument("--state-dir", default=default,
                        help="override the state directory")
    parser.add_argument("--mode", choices=list(config_mod.MODES), default=default,
                        help="observe (default) or assist")
    parser.add_argument("--role", type=_non_empty_text, default=default,
                        help="role name for this run (default: config's role, "
                             "else supervisor)")
    parser.add_argument("--source", choices=list(config_mod.SOURCES), default=default,
                        help="override github.source (none|fixture|live)")
    parser.add_argument("--allowlist", default=default,
                        help="project/issue/action allowlist JSON "
                             "(default: engine.project_allowlist, else "
                             "config/allowlist.json)")
    parser.add_argument("--session-api", choices=list(SESSION_APIS), default=default,
                        help="session console: real (default, production) or "
                             "none (isolated runs; every call raises)")


def build_parser() -> argparse.ArgumentParser:
    from . import (
        cli,  # handlers live there; imported here to keep the direction one-way
    )

    parser = argparse.ArgumentParser(prog="super_agent",
                                     description="Deterministic task engine (M0 skeleton)")
    _add_common(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_once = sub.add_parser("once", help="run exactly one round and exit")
    _add_common(p_once, suppress=True)
    _common_options(p_once)
    p_once.set_defaults(func=cli.cmd_once)

    p_run = sub.add_parser("run", help="run rounds until SIGINT/SIGTERM")
    _add_common(p_run, suppress=True)
    _common_options(p_run)
    p_run.add_argument("--interval", type=_positive_float, default=None,
                       help="seconds between rounds (default: github.poll_interval_s)")
    p_run.add_argument("--max-failures", type=_positive_int,
                       default=DEFAULT_MAX_FAILURES,
                       help="give up after N consecutive failed rounds "
                            f"(default {DEFAULT_MAX_FAILURES})")
    p_run.add_argument("--max-rounds", type=_non_negative_int, default=0,
                       help="stop after N rounds, 0 = run forever")
    p_run.set_defaults(func=cli.cmd_run)

    p_status = sub.add_parser("status", help="show only items that need a person")
    _add_common(p_status, suppress=True)
    p_status.add_argument("--outbox", action="store_true",
                          help="also list waiting_person/uncertain outbox "
                               "actions (default: index.json only)")
    p_status.add_argument("--all", action="store_true",
                          help="also list dismissed entries, with the audit "
                               "(resolved_at=/by/via comment/entries)")
    p_status.set_defaults(func=cli.cmd_status)

    p_doctor = sub.add_parser("doctor", help="check bus, source, cursor, assignments")
    _add_common(p_doctor, suppress=True)
    # ISS-101: a read-only view. Name the key and get that project's
    # environment document; it needs no bus and no source.
    p_doctor.add_argument("--project", default=None,
                          help="print one project's environment document "
                               "(file name = gh_projects.json key)")
    p_doctor.set_defaults(func=cli.cmd_doctor)

    p_init = sub.add_parser(
        "init", help="create a workbench skeleton in an empty directory")
    _add_common(p_init, suppress=True)
    p_init.add_argument("--root", default=None,
                        help="directory to build the skeleton in (required)")
    p_init.add_argument("--force", action="store_true",
                        help="rebuild over an existing config/agent.json")
    p_init.add_argument("--json", action="store_true",
                        help="machine-readable result")
    p_init.set_defaults(func=cli.cmd_init)

    p_inspect = sub.add_parser(
        "inspect", help="show what a workbench root resolves to (read-only)")
    _add_common(p_inspect, suppress=True)
    p_inspect.add_argument("--root", default=None,
                           help="workbench directory (default: $SAFKC_WORKBENCH, "
                                "then the events.jsonl reverse inference)")
    p_inspect.add_argument("--json", action="store_true",
                           help="machine-readable result (the shape the UI reads)")
    p_inspect.set_defaults(func=cli.cmd_inspect)

    p_unblock = sub.add_parser("unblock", help="move one blocked assignment back to working")
    _add_common(p_unblock, suppress=True)
    _index_options(p_unblock, suppress=True)
    p_unblock.add_argument("--id", required=True,
                           help="assignment id (asg_<issue>_<role>_<n>)")
    p_unblock.add_argument("--reason", default="",
                           help="why the block is over (recorded in the event)")
    p_unblock.set_defaults(func=cli.cmd_unblock)

    p_resolve = sub.add_parser(
        "resolve", help="dismiss one needs_person entry (exit 2 = some keys not written)")
    _add_common(p_resolve, suppress=True)
    _index_options(p_resolve, suppress=True)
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
    _add_common(p_replay, suppress=True)
    _index_options(p_replay, suppress=True)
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
    _add_common(p_resume, suppress=True)
    _index_options(p_resume, suppress=True)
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

    p_rec = sub.add_parser("reconcile",
                          help="three-way session check: replay x sessions.json x live")
    _add_common(p_rec, suppress=True)
    p_rec.add_argument("--at", default=None, help="ISO instant for the replay side")
    p_rec.add_argument("--live-file", default=None,
                       help="saved `sess.py list` output instead of querying the server")
    p_rec.add_argument("--no-server", action="store_true",
                       help="skip the live side (then exit 2 = UNKNOWN, never ok)")
    p_rec.set_defaults(func=cli.cmd_reconcile)

    p_brief = sub.add_parser("brief", help="short recovery brief (six sections)")
    _add_common(p_brief, suppress=True)
    p_brief.add_argument("--for", dest="for_", choices=("supervisor", "pm"),
                         default="supervisor", help="audience (default supervisor)")
    p_brief.add_argument("--project", default=None,
                         help="project name (required with --for pm)")
    p_brief.add_argument("--max-lines", type=_positive_int, default=60,
                         help="line cap (default 60)")
    p_brief.add_argument("--max-bytes", type=_positive_int, default=8 * 1024,
                         help="byte cap (default 8192)")
    p_brief.add_argument("--preview-chars", type=_non_negative_int, default=120,
                         help="per-item text clip (default 120)")
    p_brief.add_argument("--lwa", default=None,
                         help="workbench checkout root (default: engine.lwa_root; "
                              "there is no directory-name guess)")
    p_brief.add_argument("--full", action="store_true",
                         help="no cap: every item, nothing dropped")
    p_brief.set_defaults(func=cli.cmd_brief)

    p_ctx = sub.add_parser("context", help="one issue card (no full comment bodies)")
    _add_common(p_ctx, suppress=True)
    p_ctx.add_argument("--issue", required=True,
                       help="owner/name#12, #12, or 12 (with github.repo configured)")
    p_ctx.add_argument("--fixture", default=None,
                       help="read the issue from a fixture file instead of GitHub")
    p_ctx.add_argument("--preview-chars", type=_non_negative_int, default=120,
                       help="per-comment clip (default 120)")
    p_ctx.set_defaults(func=cli.cmd_context)

    p_rep = sub.add_parser("reporter", help="read-only first screen: what needs me")
    _add_common(p_rep, suppress=True)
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
                       p_unblock, p_resolve, p_replay, p_resume, p_rec, p_brief,
                       p_ctx, p_rep):
        sub_parser.set_defaults(_has_common=True)

    return parser




__all__ = ["SESSION_APIS", "build_parser"]
