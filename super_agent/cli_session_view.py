"""The session-side read views: replay rendering, the live sids probe, config.

Why this module exists (#81 里程碑 1)
------------------------------------
``cli.py`` was over its line budget and had to gain ``inspect``. The honest way
to make room is to move a real subject out, not to compress the new command.
These three pieces share one subject -- "what do the session sources say, and
how is that printed" -- and none of them builds an engine or starts a round.

``cmd_reconcile`` stays in ``cli.py``: it *does* build an engine and owns that
command's exit-code contract. It calls :func:`live_sids` here, so the probe and
its parsing live in one place (they were split across two functions that had to
agree about what ``console list`` prints).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from . import config as config_mod
from . import session_events

#: Printed where a section has no rows. Same string ``cli`` uses for ``status``.
NONE_TEXT = "无"


def render_replay(engine, at) -> int:
    """``replay --at <ISO>`` / ``replay --sessions``: session truth as of an instant."""
    try:
        state = engine.replay_sessions(at)
    except session_events.SessionStreamNotConfigured as exc:
        print(f"replay refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"replay failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    missing = " (missing)" if state.get("missing") else ""
    print(f"session replay  events={state['events_path']}{missing} "
          f"at={at or '(newest)'} applied={state['applied']} skipped={state['skipped']}")
    active = state["keys_active"]
    if not active:
        print(NONE_TEXT)
    for key in sorted(active):
        sid = active[key]
        rec = state["sessions"].get(sid) or {}
        profile = rec.get("profile") or {}
        profile_text = ",".join(f"{k}={profile[k]}" for k in sorted(profile)) or "-"
        print(f"- {key:<16} sid={sid[:26]:<28} role={rec.get('role') or '-':<10} "
              f"issue={rec.get('issue') if rec.get('issue') is not None else '-':<6} "
              f"profile={profile_text}")
    if len(active) < len(state["keys"]):
        dropped = sorted(set(state["keys"]) - set(active))
        print(f"archived-or-gone keys: {', '.join(dropped)}")
    return 0


def load_config() -> dict:
    """This package's config, private overrides included (one loader, one gate)."""
    from . import agent_config
    return config_mod.load(overrides=agent_config.overrides())


def live_sids(live_file: str | None) -> set[str]:
    """Live sids from a saved console list, or by asking this package's console.

    The console is :mod:`super_agent.console` -- this checkout's own module, run
    as ``python -m super_agent.console list`` with ``cwd`` set to the checkout so
    the package is importable. The module form is required, not a preference:
    running the file by path breaks its relative imports
    (``ImportError: attempted relative import with no known parent package``).

    ``engine.session_console_path`` (when configured) may name another console,
    but it is still invoked as a module or an executable that answers ``list``.
    """
    if live_file:
        return session_events.parse_server_list(Path(live_file))
    checkout = Path(__file__).resolve().parents[1]
    configured: list[str] = []
    try:
        console_cfg = str((load_config().get("engine") or {}).get(
            "session_console_path") or "").strip()
    except Exception:                     # noqa: BLE001  config faults surface elsewhere
        console_cfg = ""
    if console_cfg.startswith("-m "):
        configured = [sys.executable, *console_cfg.split()]
    elif console_cfg:
        configured = [sys.executable, console_cfg]
    console_module = checkout / "super_agent" / "console.py"
    if not configured and not console_module.is_file():
        raise RuntimeError("session console not found: super_agent/console.py")
    argv = configured or [sys.executable, "-m", "super_agent.console", "list"]
    if configured:
        argv = argv + ["list"]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          cwd=str(checkout), check=False)
    if done.returncode != 0:
        raise RuntimeError(
            (done.stderr or done.stdout or "console list failed").strip()[:200])
    return session_events.parse_sids(done.stdout or "")


__all__ = ["NONE_TEXT", "live_sids", "load_config", "render_replay"]
