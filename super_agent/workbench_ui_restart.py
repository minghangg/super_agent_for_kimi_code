"""「改了没重启」：配置与代码比进程新的那两件事（#147 范围第 21 项）。

Why this module exists
----------------------
The engine reloads **only** the allowlist. ``agent.json`` is read once at
startup, so a document edited afterwards keeps running the old values while
every page shows the new ones. Measured 2026-11-29: config edited 04:06, engine
started 01:42, deliveries refused for hours until somebody restarted it by hand,
and no page carried the two timestamps.

Both comparisons already exist in :mod:`super_agent.workbench_ui_health`:
``config_state`` compares the newest config mtime against ``started_at``, and
``commit_check`` compares the process's ``code_commit`` against this checkout's
``HEAD``. Nothing here recomputes either — a second rule would eventually
disagree with the health page about the same deployment.

Two answers are first-class and must not collapse into "fine":

* **``known=False``** — no ``health.json``, so nothing can be compared. "Cannot
  tell" is not "no restart needed".
* **``restart_pending=None``** — the snapshot has no usable ``started_at``.

It lives in its own module because :mod:`super_agent.workbench_ui_config` was at
its line budget and the subject is different: the config page lists *what is
declared*, this one answers *whether the running process has it*.
"""
from __future__ import annotations

from pathlib import Path

#: The sentence the config page owes every declarable row. Static because the
#: fact is static: no configuration edit takes effect without a restart.
RESTART_NOTE = "本项改后需重启引擎：引擎只热重载 allowlist，agent.json 不热重载。"


def restart_state(insp: dict) -> dict:
    """``{known, restart_pending, head, commit_comparison, notes, ...}``.

    Reads the same two facts the health page prints and adds the one line a
    reader needs above a list of settings: editing any of them requires a
    restart. Never raises for a missing snapshot — the page must stay usable in
    order to show that it is missing.
    """
    from . import health
    from . import workbench_ui_config as config_mod
    from . import workbench_ui_health as health_mod

    ev = insp.get("evidence") or {}
    root = Path(str(ev.get("root") or ""))
    cfg = Path(str(ev.get("config_path") or ""))
    doc, _problem = config_mod.document(cfg)
    path = config_mod.runtime_file(root, doc, cfg, "health.json")
    snap: dict = {}
    if path is not None:
        try:
            snap = health.read(path) or {}
        except (OSError, ValueError):
            snap = {}
    config = health_mod.config_state(root, ev, snap.get("started_at"))
    commit = health_mod.commit_check(str(snap.get("code_commit") or ""))
    notes = [RESTART_NOTE]
    if config.get("restart_pending") is True:
        notes.append(f"配置比进程新（改于 {config.get('mtime')}）："
                     "当前进程仍在用旧配置")
    elif config.get("restart_pending") is None:
        notes.append(f"无法判断改了有没有重启：{config.get('problem')}")
    if commit.get("comparison") == "different":
        notes.append(commit.get("hint") or "进程跑的不是当前 HEAD：改过的代码还没生效")
    return {
        "known": bool(snap),
        "config_path": config.get("path") or "",
        "config_mtime": config.get("mtime") or "",
        "restart_pending": config.get("restart_pending"),
        "head": commit.get("head") or "",
        "commit_comparison": commit.get("comparison") or "unavailable",
        "notes": notes,
    }


__all__ = ["RESTART_NOTE", "restart_state"]
