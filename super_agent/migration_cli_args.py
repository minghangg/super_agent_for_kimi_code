"""CLI argument helpers for the migration command family."""
from __future__ import annotations


def parse_remaps(pairs) -> tuple[dict, str]:
    """``["rust.cwd=D:/x", ...]`` -> ``({"rust.cwd": "D:/x"}, "")``.

    A malformed pair is refused rather than skipped: ``--remap rust.cwd`` doing
    nothing would leave the preview reporting "unresolved" for a value the
    operator believes they just placed.
    """
    out: dict = {}
    for raw in pairs or ():
        text = str(raw or "").strip()
        if not text:
            continue
        key, sep, new = text.partition("=")
        key, new = key.strip(), new.strip()
        if not sep or not key or not new:
            return {}, f"--remap 需要 KEY.DIR=NEW 形式，实际 {text!r}"
        if "." not in key:
            return {}, f"--remap 的键要写成 <项目>.<字段>，实际 {key!r}"
        out[key] = new
    return out, ""


def _full_only(parser) -> None:
    """Narrow the shared ``--mode`` to ``full`` on the export subcommand.

    ``--mode`` is a common option (``observe``/``assist`` for the engine), so a
    second ``--mode`` would be a conflicting option string. This re-points the
    one that exists: a migration needs the runtime state, and ``config_only`` is
    refused by :func:`export` with the reason rather than by argparse silently.
    """
    for action in parser._actions:
        if "--mode" in action.option_strings:
            action.choices = ["full"]
            action.default = "full"
            action.help = "full only: a migration needs the runtime state"
            return

__all__ = ["_full_only", "parse_remaps"]
