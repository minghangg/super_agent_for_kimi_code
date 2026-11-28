"""The option groups every subcommand shares, and the type validators.

Why this module exists (#81 里程碑 1, QA 7246069904 P1-3)
-------------------------------------------------------
``cli_parser`` was 316 lines: 190 of them one ``build_parser`` table, ~90 a set
of option groups and validators that every subcommand reuses. Those are two
different jobs — "what flags exist" and "which commands share them" — and only
the first is a table. Splitting them puts each file under 300 lines without
compressing anything.

``SUPPRESS`` matters and is the reason these groups are functions rather than
constants: a subparser must not write its default over a value the operator gave
before the subcommand (``--mode observe doctor``), so the group is added with
``default=argparse.SUPPRESS`` on subcommands.
"""
from __future__ import annotations

import argparse

#: Choices for ``--session-api``: ``real`` (production) or ``none`` (isolated).
SESSION_APIS = ("real", "none")


def index_options(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    """``--accept-empty-index``: the explicit answer to ``IndexRefused``.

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


def common_options(parser: argparse.ArgumentParser) -> None:
    """Flags shared by the commands that can start a round.

    ``--allow-empty-cursor`` is the explicit "re-scan every comment" answer to
    ``store.CursorRefused``. It is a flag on the round-running commands, never a
    setting: a default would quietly re-enable the silent full re-scan the guard
    exists to stop.
    """
    parser.add_argument("--allow-empty-cursor", action="store_true",
                        help="run even when cursor.json cannot be trusted, "
                             "accepting a full re-scan of every comment")
    index_options(parser)


def positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return value


def positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return value


def non_empty_text(text: str) -> str:
    value = str(text).strip()
    if not value:
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """The options every command accepts. On subcommands they use SUPPRESS so
    they do not clobber a value given before the subcommand (``--mode`` works on
    either side)."""
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--config", default=default, help="path to a JSON config file")
    parser.add_argument("--state-dir", default=default,
                        help="override the state directory")
    from . import config as config_mod

    parser.add_argument("--mode", choices=list(config_mod.MODES), default=default,
                        help="observe (default) or assist")
    parser.add_argument("--role", type=non_empty_text, default=default,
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


__all__ = ["SESSION_APIS", "add_common", "common_options", "index_options",
           "non_empty_text", "non_negative_int", "positive_float", "positive_int"]
