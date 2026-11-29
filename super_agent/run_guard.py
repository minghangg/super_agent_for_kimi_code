"""The gates a run passes before its first round (#155).

Split out of ``cli`` because these five checks share one shape and one
question: *may this process start, and what must it say first?* They used to
live next to ``cmd_once`` / ``cmd_run``, which made ``cli.py`` carry both the
argument surface and the boot sequence, and a 400-line file grow past 800 by
being "the obvious place" for every new refusal.

The order is not cosmetic and is documented where it is enforced: the cursor is
refused **before** recovery, because recovery replays ``prepared`` outbox rows
and a replay is a POST. The allowlist is refused before the lock is taken, so a
bad file does not leave a taken lock behind.

Everything here returns an exit code or ``None``; nothing raises for an
expected fault. Printing is the caller's job — except :func:`preflight`, whose
whole purpose is to say one WARN per fault on stderr, the convention the CLI
already uses for ``WARN`` lines.
"""
from __future__ import annotations

import sys

from . import config_boot
from . import store as store_mod
from .config import ConfigError


class ConfigRefused(ConfigError):
    """A broken boot configuration, refused before the first round (#155).

    A ``ConfigError`` so every entry point's existing handler reports it as
    rc=2 with the message intact — the same shape ``AllowlistError`` and
    ``WorkbenchRootMissing`` already use, and the reason this does not need a
    second exception type at each call site.
    """


def recover(engine) -> dict:
    """Startup recovery: recover -> replay prepared -> reconcile uncertain.

    ``Engine.startup`` is the production entry for the three methods that used
    to be dead code. It returns ``{"ok": False, ...}`` when recovery failed:
    the caller must not start a round then, since an unresolved outbox would be
    carried into a live loop.
    """
    startup = getattr(engine, "startup", None)
    if callable(startup):
        return startup()
    recover_ = getattr(engine, "recover", None)
    if callable(recover_):
        recover_()
    return {"ok": True, "error": ""}


def recovery_refusal(result: dict) -> int:
    print(f"recovery failed: {result.get('error') or 'unknown error'}", file=sys.stderr)
    return 1


def cursor_refusal(exc, store) -> int:
    """Refuse to run on an untrustworthy cursor, and name the way out.

    Two ways out, in the order a person should try them: rebuild the cursor
    from the event log (the ``comment.processed`` rows carry the ids), or - if
    the log is gone too - accept the re-scan explicitly. The explicit flag is
    printed as a command, so it cannot be reached by forgetting a setting.
    """
    print(f"cursor refused: {exc}", file=sys.stderr)
    print("  rebuild it first: replay each issue from the source "
          "(python -m super_agent.cli replay --issue <n>),", file=sys.stderr)
    print("  which rewrites cursor.json from the comments it reads.", file=sys.stderr)
    print("  to accept a full re-scan instead, run once with "
          "--allow-empty-cursor.", file=sys.stderr)
    print(f"  state dir: {store.root}", file=sys.stderr)
    return 4


def apply_index_options(args, store) -> None:
    """Open the write-back gate when the flag was given, and say so."""
    if not getattr(args, "accept_empty_index", False):
        return
    if store.index_unreadable:
        print(f"accepted empty index: {store.index_unreadable} "
              f"(kept copy: {store.index_quarantined or 'none'})", file=sys.stderr)
    store.accept_empty_index()


def refuse_bad_cursor(args, cfg: dict, store) -> int | None:
    """Refuse **before** recovery, or return None when the cursor is fine.

    Ordered before :func:`recover` on purpose: recovery replays ``prepared``
    outbox actions, and a replay is a POST to GitHub. Refusing after that would
    have already acted on the untrustworthy state.
    """
    if getattr(args, "allow_empty_cursor", False):
        cfg.setdefault("engine", {})["allow_empty_cursor"] = True
        return None
    problem = store.cursor_problem()
    if not problem:
        return None
    return cursor_refusal(store_mod.CursorRefused(problem), store)


def _screen(engine, store) -> dict:
    """The one place the preflight findings are computed.

    ``store.root`` is deliberately **not** passed as the root to infer from:
    it is this run's ``--state-dir``, and S4 is a fact about the deployment
    (see :func:`config_boot.root_notice`). Passing it is what let an isolated
    ``--state-dir`` silence the warning that ``inspect`` prints.
    """
    return config_boot.preflight(getattr(engine, "projects", None))


def _emit(report: dict) -> None:
    for line in report["fatal"]:
        print(f"config refused: {line}", file=sys.stderr)
    for line in report["warnings"]:
        print(f"WARN {line}", file=sys.stderr)


def preflight(engine, store) -> int | None:
    """Report the faults a round could not act on; return an exit code if fatal.

    Three misconfigurations used to be indistinguishable from "nothing to do
    today": an allowlist that does not load, an allowlist that allows nothing,
    and a workbench root that was guessed. ``doctor`` knew all three; the run
    path knew none (#155 S1-S4).

    Severity follows README: an unloadable allowlist is **fatal** (nothing can
    be allowed, so a round would be a no-op dressed as success, rc=2); a valid
    table with zero projects is **legal** and only warns — turning it into a
    failure would contradict the documented meaning of an empty table.
    """
    report = _screen(engine, store)
    if report["fatal"]:
        _emit(report)
        print("  fix the allowlist (or pass --allowlist <file>), then run again.",
              file=sys.stderr)
        return 2
    _emit(report)
    return None


def preflight_or_raise(engine, store) -> None:
    """Same judgement, for a caller that cannot return an exit code.

    ``launcher.build_engine_component`` builds the engine inside a factory and
    has no ``int`` to give back, so the fatal branch becomes
    :class:`ConfigRefused` — the same ``ConfigError`` family the CLI's one
    handler already turns into rc=2. Warnings are printed here because the
    factory is the only code that runs before the launcher's first round.
    """
    report = _screen(engine, store)
    if report["fatal"]:
        _emit(report)
        raise ConfigRefused("; ".join(report["fatal"]))
    _emit(report)
