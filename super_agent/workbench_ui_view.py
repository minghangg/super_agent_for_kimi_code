"""Read-only view models for the local workbench page (#81 里程碑 3).

Why this module exists
----------------------
The page answers three questions — what is this deployment, what is it
configured with, what has been backed up or archived — and it must answer them
**without writing anything**. Every fact comes from a service an earlier
milestone already ships:

* :func:`super_agent.workbench_service.inspect` — the root, its directories,
  the config revision and the redacted summary;
* :func:`super_agent.health.read` — the engine's own snapshot, projected onto the
  three-layer liveness rule of 重设计 §8;
* :mod:`super_agent.workbench_ui_config` — declared paths, projects, models;
* :mod:`super_agent.workbench_ui_lists` — backup packages and archive batches.

Keeping that split matters for one reason: the two other halves read *other*
kinds of thing (a document, a directory listing), and folding them in here is
how a file reaches 422 lines with three subjects, which is what happened to the
first version of this module.

Two deliberate omissions:

* **No credential value and no absolute credential path.** ``inspect`` reports
  the token *source*; the page renders the root-stripped form, so neither the
  value nor ``<root>/auth/...`` leaves this module.
* **No ``enabled`` column.** The重设计 puts the deployment switch in
  ``workbench.json``, which this repository did not adopt, and the launcher
  deliberately keeps no file of its own. A page that invented the field would be
  a second source of truth for a decision M5 owns.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import (
    agent_config_view,
    health,
    pidlock,
    timefmt,
    workbench_service,
    workbench_ui_config,
    workbench_ui_lists,
)

#: The two runtime roots the layout defines. Consulted only **after** the
#: document's own declared root, and only inside the root being inspected.
RUNTIME_ROOTS = ("data", "state")

#: 重设计 §8: a heartbeat older than five minutes is a stalled engine.
HEARTBEAT_STALE_S = 300.0


# --------------------------------------------------------------------- inspect
def inspect(root=None, *, env=None, inferred=None) -> dict:
    """The one service call; re-exported so callers do not import two modules."""
    return workbench_service.inspect(root, env=env, inferred=inferred)


def inspect_json(insp: dict) -> dict:
    """``inspect``'s answer with the two credential-adjacent paths made relative.

    ``/api/inspect.json`` used to publish the evidence unchanged, so it carried
    the absolute config path and the absolute token-file path while every page
    carried the root-relative form — one deployment described two ways, which is
    the drift this service exists to prevent. The root itself stays absolute: it
    *is* the deployment's identity, and an operator needs to see which directory
    was picked.
    """
    if not insp.get("ok"):
        return insp
    ev = dict(insp["evidence"])
    root = Path(str(ev.get("root") or ""))
    token = dict(ev.get("token") or {})
    token["file"] = _relative(token.get("file"), root)
    ev["token"] = token
    ev["config_path"] = _relative(ev.get("config_path"), root)
    return {**insp, "evidence": ev}


def _relative(raw, root: Path) -> str:
    """``raw`` relative to ``root`` when it sits inside it, else ``raw``."""
    text = str(raw or "")
    if not text or not str(root):
        return text
    try:
        return str(Path(text).resolve().relative_to(root.resolve()))
    except (ValueError, OSError):
        return text


# -------------------------------------------------------------------- overview
def overview(insp: dict) -> dict:
    """Everything the front page shows, in one plain dict."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"), "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, problem = workbench_ui_config.document(cfg)
    packages = workbench_ui_lists.rows(root)
    archive = workbench_ui_lists.archive(root)
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(root),
        "root_source": ev.get("root_source") or "",
        "schema_version": ev.get("schema_version"),
        "revision": ev.get("revision") or "",
        "config_rel": (ev.get("redacted") or {}).get("config_path") or "",
        "config_exists": bool(ev.get("config_exists")),
        "dirs": dict(ev.get("dirs") or {}),
        "missing_dirs": [name for name, ok in (ev.get("dirs") or {}).items() if not ok],
        "projects": workbench_ui_config.projects(root),
        "engine": engine(root, doc, cfg, problem),
        "backups": {"total": len(packages),
                    "rows": packages[:workbench_ui_lists.LIST_LIMIT]},
        "archive": {"ok": archive["ok"], "problem": archive["problem"],
                    "total": len(archive["batches"]),
                    "rows": archive["batches"][:workbench_ui_lists.LIST_LIMIT]},
        "credential": credential(root, ev),
    }


def credential(root: Path, ev: dict) -> dict:
    """The token **source**: env name and the file with the root stripped.

    ``inspect`` already refuses to report a value; this only makes the file
    relative, so a page never prints a path outside the workbench it describes.
    """
    token = dict(ev.get("token") or {})
    raw = str(token.get("file") or "")
    rel = raw
    if raw:
        try:
            rel = str(Path(raw).resolve().relative_to(Path(root).resolve()))
        except (ValueError, OSError):
            rel = raw
    return {"env": str(token.get("env") or ""), "file": rel,
            "env_present": bool(token.get("env_present")),
            "configured": bool(token.get("configured"))}


def engine(root: Path, doc: dict, cfg: Path, doc_problem: str) -> dict:
    """The engine's snapshot **plus** the three-layer verdict of §8.

    ``health.json``'s ``phase: running`` is not evidence of life — a crashed
    engine left it behind (measured 2026-11-15: sixteen hours, nobody noticed).
    The verdict therefore needs all three: the pid answers, the heartbeat is
    fresh, and the engine has not degraded itself.
    """
    if doc_problem:
        return {"found": False, "problem": doc_problem, "verdict": "unknown"}
    path = _health_path(root, doc, cfg)
    if path is None:
        return {"found": False, "problem": "", "verdict": "dead"}
    snap = health.read(path)
    if not snap:
        return {"found": False, "verdict": "dead",
                "problem": f"{path.name} 读不出或为空"}
    pid = snap.get("pid")
    alive = bool(pid) and pidlock.process_alive(pid)
    age = _age_s(snap.get("last_loop_at"))
    fresh = age is not None and age <= HEARTBEAT_STALE_S
    if not alive:
        verdict = "dead"
    elif not fresh:
        verdict = "stalled"
    elif snap.get("degraded"):
        verdict = "degraded"
    else:
        verdict = "healthy"
    return {
        "found": True,
        "problem": "",
        "pid": pid,
        "alive": alive,
        "phase": snap.get("phase"),
        "running": bool(snap.get("running")),
        "degraded": bool(snap.get("degraded")),
        "last_error": snap.get("last_error") or "",
        "mode": snap.get("mode") or "",
        "active_assignments": snap.get("active_assignments"),
        "code_commit": snap.get("code_commit") or "",
        "worktree_dirty": snap.get("worktree_dirty"),
        "started_at": timefmt.local(snap.get("started_at")),
        "last_loop_at": timefmt.local(snap.get("last_loop_at")),
        "last_loop_age_s": age,
        "heartbeat_fresh": fresh,
        "verdict": verdict,
    }


def _health_path(root: Path, doc: dict, cfg: Path) -> Path | None:
    """The first candidate that holds a snapshot; ``None`` when none does.

    Order: the document's declared runtime roots (``describe`` anchors them the
    one way the loader does), then the two directories the layout defines. The
    declared root comes first because a deployment on another disk keeps its
    snapshot there, and a page that only looked under ``data/`` would call a
    running engine "no snapshot".
    """
    from . import agent_config

    values = agent_config_view.describe(agent_config, doc=doc, config_path=cfg,
                                        root=root)
    candidates: list[Path] = []
    for raw in (values.get("engine_state_dir"), values.get("state_dir")):
        text = str(raw or "")
        if text and not text.startswith("("):
            candidates.append(Path(text))
    candidates.extend(root / name for name in RUNTIME_ROOTS)
    for directory in candidates:
        path = directory / "health.json"
        if path.is_file():
            return path
    return None


def _age_s(stamp) -> float | None:
    """Seconds since ``stamp`` (UTC ISO), or ``None`` when it will not parse."""
    text = str(stamp or "")
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - moment).total_seconds())


#: The two halves live in their own modules and are re-exported here so the
#: server imports one name per page, exactly like ``workbench_service`` does for
#: the milestones behind it.
config_table = workbench_ui_config.config_table
backups = workbench_ui_lists.listing
verify_package = workbench_ui_lists.verify_package

__all__ = ["HEARTBEAT_STALE_S", "RUNTIME_ROOTS", "backups", "config_table",
           "credential", "engine", "inspect", "inspect_json", "overview",
           "verify_package"]
