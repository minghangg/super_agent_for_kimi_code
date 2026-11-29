"""Configuration half of the read-only page (#81 里程碑 3, 裁决 8269554 §4.1).

Why this module exists
----------------------
``workbench_ui_view`` started as one file and passed the 300-line line on the way
in, with three subjects inside it: the engine's health, the configuration table,
and the two lists of packages. Those answer different questions and break in
different directions — a dead engine is a verdict, a bad allowlist is a refusal,
a missing package is an empty list — so they get one file each and this is the
configuration one.

**It reads the allowlist without ``allowlist.load()``.** That is the whole point
of the file being careful: ``ProjectAllowlist.reload()`` refreshes
``<allowlist>.last-good``, so calling it from a GET would write a file, and the
裁决's hard criterion 3 is "GET writes nothing" measured as a whole-tree snapshot.
The two pure halves — :func:`super_agent.allowlist.merge_overlay` and
:func:`super_agent.allowlist.validate` — are the same two the loader uses, so the
gate is not a second opinion, only the write is skipped.

Nothing here returns a credential value, and no path leaves this module absolute
unless the document declared it so.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import agent_config, agent_config_view, allowlist

#: Files read to describe one deployment's projects. The overlay narrows the
#: tracked table; it is not a second project list (:data:`allowlist.OVERLAY_FIELDS`).
ALLOWLIST_NAME = "allowlist.json"
OVERLAY_NAME = "allowlist.local.json"


def document(cfg: Path) -> tuple[dict, str]:
    """The private document, or ``({}, problem)``. Never raises.

    The reason is returned as text rather than raised: a page that dies on a
    broken document is a page nobody can use to *see* that it is broken, and
    ``inspect`` already answers ``ok=False`` for the same condition one layer up.
    """
    if not cfg.is_file():
        return {}, ""
    try:
        return agent_config.peek(cfg), ""
    except (agent_config.AgentConfigError, OSError) as exc:
        return {}, f"{cfg.name} 读不出：{type(exc).__name__}: {exc}"


def config_table(insp: dict) -> dict:
    """The redacted configuration view: declared paths, projects, model table."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"), "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    red = dict(ev.get("redacted") or {})
    rows = [
        ("配置文件", red.get("config_path")),
        ("schema_version", red.get("schema_version")),
        ("revision", red.get("revision")),
        ("state_dir", red.get("state_dir")),
        ("engine_state_dir", red.get("engine_state_dir")),
        ("sessions_dir", red.get("sessions_dir")),
        ("project_env_dir", red.get("project_env_dir")),
        ("projects_file", red.get("projects_file")),
        ("charter_root", red.get("charter_root")),
        ("token 环境变量", red.get("token_env")),
        ("token 文件", red.get("token_file")),
    ]
    doc, problem = document(Path(ev["config_path"]))
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(root),
        "fields": [[name, "" if value is None else str(value)] for name, value in rows],
        "projects": projects(root),
        "models": models(doc, problem),
        "document_problem": problem,
    }


def projects(root) -> dict:
    """``{ok, problem, rows}`` from the allowlist, read without touching it.

    ``allowlist.load`` is the obvious call and the wrong one here: its ``reload``
    refreshes ``<allowlist>.last-good``, so a GET would write. Merge and gate are
    pure, and they are the loader's own two functions.
    """
    path = Path(root) / ALLOWLIST_NAME
    if not path.is_file():
        return {"ok": False, "problem": f"{ALLOWLIST_NAME} 不存在", "rows": []}
    try:
        tracked = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "rows": [],
                "problem": f"{ALLOWLIST_NAME} 读不出：{type(exc).__name__}: {exc}"}
    if not isinstance(tracked, dict):
        return {"ok": False, "problem": f"{ALLOWLIST_NAME} 顶层不是对象", "rows": []}
    overlay: dict = {}
    local = path.with_name(OVERLAY_NAME)
    if local.is_file():
        try:
            raw = json.loads(local.read_text(encoding="utf-8"))
            overlay = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            # A broken overlay is reported by the loader the same way: the
            # tracked half stays in force. The page then shows the tracked rows.
            overlay = {}
    try:
        data = allowlist.validate(allowlist.merge_overlay(tracked, overlay))
    except (ValueError, allowlist.AllowlistError) as exc:
        return {"ok": False, "problem": f"allowlist 校验未过：{exc}", "rows": []}
    rows = []
    for name, entry in sorted((data.get("projects") or {}).items()):
        rows.append({
            "name": name,
            "repo": entry.get("repo") or "",
            "cwd": entry.get("cwd") or "",
            "mode": entry.get("mode") or "",
            "creation_mode": entry.get("creation_mode") or "",
            "at_mode": bool(entry.get("at_mode")),
            "issues": len(entry.get("issues") or []),
            "actions": list(entry.get("actions") or []),
        })
    return {"ok": True, "problem": "", "rows": rows}


def models(doc: dict, doc_problem: str) -> dict:
    """The declared model table, named and read through the one parser.

    ``pick_worker_model.load_profiles`` is reused rather than re-implemented: it
    already owns "what a valid table is" and degrades to the built-in default
    with a WARN. The page shows the declared path *and* the rotation in force, so
    "declared but unreadable" cannot look like "declared and used".
    """
    from . import pick_worker_model

    declared = str(((doc.get("engine") or {}).get("model_profiles_path")
                    or (doc.get("models") or {}).get("profiles_file") or "")).strip()
    builtin = _rotation(pick_worker_model.ROTATION)
    rotation: list[dict] = []
    profiles: list[str] = []
    if declared:
        try:
            table = pick_worker_model.load_profiles(declared)
        except OSError:
            table = {}
        rotation = _rotation(table.get("rotation") or [])
        profiles = sorted(table.get("profiles") or {})
    return {"declared": declared, "problem": doc_problem,
            "builtin": builtin, "rotation": rotation, "profiles": profiles}


def _rotation(rows) -> list[dict]:
    return [{"model": str(row.get("model") or ""),
             "effort": str(row.get("effort") or "")}
            for row in rows if isinstance(row, dict)]


__all__ = ["ALLOWLIST_NAME", "OVERLAY_NAME", "config_table", "document", "models",
           "projects"]
