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
    health,
    health_projection,
    pidlock,
    timefmt,
    workbench_service,
    workbench_ui_config,
    workbench_ui_lists,
)

#: The two runtime roots the layout defines, re-exported from the module that
#: owns the candidate order (:func:`workbench_ui_config.runtime_dirs`).
RUNTIME_ROOTS = workbench_ui_config.RUNTIME_ROOTS

#: 重设计 §8: a heartbeat older than five minutes is a stalled engine.
HEARTBEAT_STALE_S = health_projection.DEFAULT_STALE_AFTER_S


# --------------------------------------------------------------------- inspect
def inspect(root=None, *, env=None, inferred=None, engine_config=None,
            engine_config_source="") -> dict:
    """The one service call; re-exported so callers do not import two modules."""
    return workbench_service.inspect(
        root, env=env, inferred=inferred, engine_config=engine_config,
        engine_config_source=engine_config_source)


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
    if isinstance(ev.get("engine_config"), dict):
        from . import workbench_engine_config as engine_mod

        ev["engine_config"] = engine_mod.public(ev["engine_config"])
        ev["engine_config_path"] = ev["engine_config"]["path"]
    return {**insp, "evidence": ev}


def _relative(raw, root: Path) -> str:
    """Kept as a local name; the rule lives in :mod:`workbench_ui_config`."""
    return workbench_ui_config.relative_to_root(raw, root)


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
        "projects": workbench_ui_config.projects(root, doc, cfg),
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
    return {"env": str(token.get("env") or ""),
            "file": workbench_ui_config.relative_to_root(raw, root),
            "env_present": bool(token.get("env_present")),
            "configured": bool(token.get("configured"))}


def engine(root: Path, doc: dict, cfg: Path, doc_problem: str) -> dict:
    """The engine's snapshot, judged once by :func:`health_projection.project`.

    ``health.json``'s ``phase: running`` is not evidence of life — a crashed
    engine left it behind (measured 2026-11-15: sixteen hours, nobody noticed).
    The verdict is the projection's, not this module's: ``/healthz`` already
    answers from it, and a page that probed the pid and aged the heartbeat
    beside it was a second rule that disagreed — a clean stop read 「正常」
    and a stopped engine could read 「未运行」.

    This function keeps only what a page needs and the projection does not
    publish: the snapshot's own display fields, and the word for the state.
    ``process_alive`` / ``heartbeat_fresh`` / ``last_loop_age_s`` are passed
    through from the projection so the words come from the same facts.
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
    view = health_projection.project(
        snap, now=datetime.now(timezone.utc).timestamp(),
        stale_after_s=HEARTBEAT_STALE_S, process_state=pidlock.process_state)
    stopped = str(view["phase"] or "").strip().lower() == "stopped"
    alive = bool(view["engine_alive"])
    if stopped:
        verdict = "failed" if view["degraded"] else "stopped"
    elif not alive:
        gone = view["process_alive"] is False or view["pid"] is None
        verdict = "dead" if gone else "stalled"
    elif view["degraded"]:
        verdict = "degraded"
    else:
        verdict = "healthy"
    return {
        "found": True,
        "problem": "",
        "pid": view["pid"],
        "alive": alive,
        "process_alive": view["process_alive"],
        "phase": view["phase"],
        "running": bool(view["running"]),
        "degraded": bool(view["degraded"]),
        "last_error": view["last_error"],
        "mode": snap.get("mode") or "",
        "active_assignments": snap.get("active_assignments"),
        "code_commit": snap.get("code_commit") or "",
        "worktree_dirty": snap.get("worktree_dirty"),
        "started_at": timefmt.local(snap.get("started_at")),
        # ``started_at`` above is for printing; the raw instant is what a
        # comparison needs. #150 C1 asks 「配置比进程新吗」, which cannot be
        # answered from a ``%m-%d %H:%M`` string without guessing the year.
        "started_at_utc": str(snap.get("started_at") or ""),
        "last_loop_at": timefmt.local(snap.get("last_loop_at")),
        "last_loop_age_s": view["last_loop_age_s"],
        "heartbeat_fresh": view["heartbeat_fresh"],
        "verdict": verdict,
    }


def _health_path(root: Path, doc: dict, cfg: Path) -> Path | None:
    """The first candidate that holds a snapshot; ``None`` when none does.

    One implementation lives in :func:`workbench_ui_config.runtime_file`, which
    the assignment ledger and the delivery alert read through too: two spellings
    of "where does runtime live" is how a page and a table end up describing
    different deployments.
    """
    return workbench_ui_config.runtime_file(root, doc, cfg, "health.json")


#: The two halves live in their own modules and are re-exported here so the
#: server imports one name per page, exactly like ``workbench_service`` does for
#: the milestones behind it.
config_table = workbench_ui_config.config_table
backups = workbench_ui_lists.listing
verify_package = workbench_ui_lists.verify_package

__all__ = ["HEARTBEAT_STALE_S", "RUNTIME_ROOTS", "backups", "config_table",
           "credential", "engine", "inspect", "inspect_json", "overview",
           "verify_package"]
