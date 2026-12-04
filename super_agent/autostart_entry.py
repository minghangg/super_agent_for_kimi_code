"""What a POSIX autostart entry must actually run (#204 r5).

Why this module exists
----------------------
``decide_watch.py`` and ``monitor.py`` are **not runnable programs**. Both are
assembled by a host that injects their dependencies, and both refuse to start on
a partial set: ``decide_watch.missing_injections()`` requires ten injections,
``monitor.missing_injections()`` requires seven, and neither argparse has a flag
that supplies one. Launching either by file path fails earlier still --
``ImportError: attempted relative import with no known parent package``.

Until r5 the autostart entries pointed at exactly those paths, so every unit and
every ``@reboot`` line was a job that could not start. Rendering and read-back
agreed with each other perfectly, which is what let it pass: agreement is not
liveness.

The one self-sufficient entry is ``python -m super_agent.launcher run``
(``launcher.py:203``): it takes the engine lock, builds every component through
the same configuration chain ``cli`` uses, and needs no injection. So the POSIX
entry names it, and carries the same flags the workbench start script uses --
``--mode`` / ``--source`` / ``--state-dir`` / ``--config`` / ``--allowlist``,
each **global**, i.e. before the ``run`` subcommand. argparse attaches them to
the top-level parser; after ``run`` they are ``unrecognized arguments``
(measured, rc=2 -- the same defect r3 fixed in the shell scripts).

Nothing here is guessed
-----------------------
Every flag value comes from an injection the caller already has, or the entry is
built without it:

* ``--state-dir`` and ``--config`` from the host's declared paths;
* ``--allowlist`` from the host's project policy file;
* ``--mode`` / ``--source`` from the engine config, only when it names one.

A missing value is left out rather than filled with a default: the launcher's own
chain then decides, which is a declared answer, not a guessed one.
"""
from __future__ import annotations

import json
from pathlib import Path

from .autostart_startup import Spec


#: Raised when a flag value cannot be determined without guessing. A missing
#: *file* is "declares nothing"; an unreadable or unparsable one is this.
class EntryConfigError(RuntimeError):
    """The config a flag must come from exists but cannot be read."""

#: The module form of the single self-sufficient entry point.
LAUNCHER_MODULE = "super_agent.launcher"

#: Flags that must precede the ``run`` subcommand. Order is the documented one
#: (``new_workbench/scripts/start_launcher.sh``); kept as one tuple so the unit
#: renderer, the cron renderer and the read-back cannot drift apart.
GLOBAL_FLAGS = ("--mode", "--source", "--state-dir", "--config", "--allowlist")


def launcher_args(*, mode: str = "", source: str = "",
                  state_dir: str = "", config: str = "",
                  allowlist: str = "") -> list[str]:
    """Global flags then ``run``. Empty values are omitted, never defaulted."""
    pairs = (("--mode", mode), ("--source", source), ("--state-dir", state_dir),
             ("--config", config), ("--allowlist", allowlist))
    words: list[str] = []
    for flag, value in pairs:
        text = (value or "").strip()
        if text:
            words += [flag, text]
    words.append("run")
    return words


def launcher_spec(spec: Spec, **flags: str) -> Spec:
    """``spec`` rewritten to start the launcher, keeping its name and workdir.

    ``script`` stays as the caller passed it because it is what derives the
    default ``workdir`` and what the read-back used to compare against; the
    command line no longer names it (``entry_words`` prefers ``module``).
    """
    spec.module = LAUNCHER_MODULE
    spec.args = launcher_args(**flags)
    return spec


def config_values(config: dict | None) -> tuple[str, str]:
    """``(mode, source)`` the engine config names, or ``("", "")`` where silent.

    Read, not defaulted: ``config.validate`` already refuses an unknown value, so
    anything non-empty here is a value this deployment actually declared.
    """
    cfg = config or {}
    mode = str(cfg.get("mode") or "").strip()
    source = str((cfg.get("github") or {}).get("source") or "").strip()
    return mode, source


#: What the two silent flags mean. ``config_defaults.DEFAULTS`` answers
#: ``observe`` / ``none``, so an entry that leaves them out starts a login engine
#: that reads everything and acts on nothing -- healthy, and useless (#204 r5).
SILENT_MODE = "observe"
SILENT_SOURCE = "none"


def undeclared_note(mode: str, source: str) -> str:
    """One sentence naming what an omitted flag will resolve to, or ``""``.

    A note rather than a refusal: leaving the flag out is legitimate when the
    deployment's config file declares the value. What is not legitimate is the
    operator believing the entry inherits a mode they never wrote, so the
    install path prints this.
    """
    missing = []
    if not mode:
        missing.append(f"--mode 未声明，将按默认 {SILENT_MODE}（只读，不派单）")
    if not source:
        missing.append(f"--source 未声明，将按默认 {SILENT_SOURCE}（不连 GitHub）")
    return "；".join(missing)


def allowlist_declared(config_path) -> str:
    """``engine.project_allowlist`` from the config file, or ``""`` if it has none.

    Read straight from the file rather than through :func:`config.load`, because
    this runs at *install* time and a full validation failure would be reported
    as "cannot even render the unit". What must not happen is the other
    conflation: a file that exists and cannot be parsed is **not** "declares
    nothing", so it raises :class:`EntryConfigError` instead of returning ``""``
    (``fail_loud.md`` §2.3: "没有" and "读不出" stay distinguishable).
    """
    if not config_path:
        return ""
    path = Path(config_path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise EntryConfigError(
            f"读不出 {path}（{type(exc).__name__}: {exc}）；"
            f"无法确定 --allowlist，拒绝生成可能指向错白名单的自启条目") from exc
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise EntryConfigError(
            f"{path} 不是合法 JSON（{exc}）；拒绝生成自启条目") from exc
    if not isinstance(doc, dict):
        raise EntryConfigError(f"{path} 顶层不是对象；拒绝生成自启条目")
    return str((doc.get("engine") or {}).get("project_allowlist") or "").strip()


def flags_for(*, state, config_path, allowlist: str = "") -> dict:
    """The five flag values for one host, each ``""`` when genuinely absent."""
    return {
        "state_dir": str(state) if state else "",
        "config": str(config_path) if config_path else "",
        "allowlist": allowlist or allowlist_declared(config_path),
    }


def spec_for(spec: Spec, *, state, config_path, config: dict | None = None,
             allowlist: str = "") -> Spec:
    """``spec`` pointed at the launcher, with the flags this host can supply."""
    mode, source = config_values(config)
    spec.entry_note = undeclared_note(mode, source)
    return launcher_spec(
        spec, mode=mode, source=source,
        **flags_for(state=state, config_path=config_path, allowlist=allowlist))


__all__ = [
    "GLOBAL_FLAGS",
    "LAUNCHER_MODULE",
    "SILENT_MODE",
    "SILENT_SOURCE",
    "EntryConfigError",
    "allowlist_declared",
    "config_values",
    "flags_for",
    "launcher_args",
    "launcher_spec",
    "spec_for",
    "undeclared_note",
]
