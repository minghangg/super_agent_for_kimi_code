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

from . import agent_config, agent_config_view, allowlist, workbench_ui_restart

#: Files read to describe one deployment's projects. The overlay narrows the
#: tracked table; it is not a second project list (:data:`allowlist.OVERLAY_FIELDS`).
ALLOWLIST_NAME = "allowlist.json"
OVERLAY_NAME = "allowlist.local.json"

#: The two runtime roots the layout defines. Consulted only **after** the
#: document's own declared root, and only inside the root being inspected.
RUNTIME_ROOTS = ("data", "state")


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


def relative_to_root(raw, root) -> str:
    """``raw`` relative to ``root`` when it sits inside it, else ``raw``.

    One spelling for every path this page publishes: the root is the
    deployment's identity, everything below it is not.
    """
    text = str(raw or "")
    if not text or not str(root):
        return text
    try:
        return Path(text).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return text


def runtime_dirs(root, doc: dict, cfg) -> list[Path]:
    """Directories a runtime file may live in, in the order the loader anchors.

    The document's declared roots come first because a deployment on another
    disk keeps its runtime there; ``data``/``state`` follow because that is the
    layout. Both callers (the health snapshot and the assignment ledger) need
    this order, so it has one implementation (#148).
    """
    values = agent_config_view.describe(agent_config, doc=doc, config_path=cfg,
                                        root=root)
    dirs: list[Path] = []
    for raw in (values.get("engine_state_dir"), values.get("state_dir")):
        text = str(raw or "")
        if text and not text.startswith("("):
            dirs.append(Path(text))
    dirs.extend(Path(root) / name for name in RUNTIME_ROOTS)
    return dirs


def runtime_dir(root, doc: dict, cfg, name: str) -> Path | None:
    """The first existing ``<runtime root>/<name>`` directory, else ``None``.

    ``name`` may contain a separator (``"heartbeat"`` does not; a nested one
    would). Only *directories*: a file of the same name is not the directory a
    reader asked for, and answering it would make ``runtime_file`` look inside a
    file.
    """
    for directory in runtime_dirs(root, doc, cfg):
        path = Path(directory) / name
        if path.is_dir():
            return path
    return None


def runtime_file(root, doc: dict, cfg, name: str) -> Path | None:
    """The first existing ``<runtime root>/<name>`` file, else ``None``.

    One implementation for the four readers that phrase the same question —
    the health snapshot, the assignment ledger, the delivery alert and the
    ``/health`` page. It used to be three (``_health_path``, ``_first``,
    ``ledger_path``), each with its own idea of which candidate count and in
    which order; they agreed only because nobody had changed one yet.
    """
    for directory in runtime_dirs(root, doc, cfg):
        path = Path(directory) / name
        if path.is_file():
            return path
    return None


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
        "projects": projects(root, doc, Path(ev["config_path"])),
        "models": models(doc, problem),
        "document_problem": problem,
        # #147 item 21: the restart fact lives in its own module, so this file
        # keeps listing declarations and does not grow a second subject.
        "restart": workbench_ui_restart.restart_state(insp),
    }


def allowlist_path(root, doc: dict, cfg) -> Path:
    """Where the project table lives: the document's declaration, else the root.

    ``github.allowlist_file`` is the engine's own declaration
    (:func:`super_agent.agent_config.allowlist_file`), and a deployment may put
    the file outside the root — the live workbench does exactly that. Reading
    ``<root>/allowlist.json`` unconditionally made the page show a different
    project table from the one the engine enforces, which is the "two answers"
    failure this service exists to prevent (#148 QA counterexample). The
    fallback stays ``<root>/allowlist.json`` because that is the layout's floor
    document, and it is where a workbench without the key keeps its table.
    """
    from . import config_paths as path_rules

    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    # ``declared`` passes an absolute value through unchanged; a relative one is
    # anchored at the **workbench root**, not the process working directory.
    # ``agent_config.allowlist_file`` leaves a relative value to the caller, and
    # for the engine that caller is a CLI whose cwd is the checkout — a page has
    # no such cwd, and resolving against it would make one deployment answer two
    # ways depending on where the server was started.
    raw = path_rules.declared(github.get("allowlist_file"))
    if not raw:
        return Path(root) / ALLOWLIST_NAME
    path = Path(raw)
    return path if path.is_absolute() else Path(root) / path


def projects(root, doc: dict | None = None, cfg=None) -> dict:
    """``{ok, problem, path, rows}`` from the allowlist, read without touching it.

    ``allowlist.load`` is the obvious call and the wrong one here: its ``reload``
    refreshes ``<allowlist>.last-good``, so a GET would write. Merge and gate are
    pure, and they are the loader's own two functions.
    """
    path = (Path(root) / ALLOWLIST_NAME if doc is None
            else allowlist_path(root, doc, cfg))
    rel = relative_to_root(path, root)
    if not path.is_file():
        return {"ok": False, "problem": f"{rel} 不存在", "rows": [], "path": rel}
    try:
        tracked = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "rows": [], "path": rel,
                "problem": f"{rel} 读不出：{type(exc).__name__}: {exc}"}
    if not isinstance(tracked, dict):
        return {"ok": False, "path": rel, "problem": f"{rel} 顶层不是对象", "rows": []}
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
        return {"ok": False, "path": rel,
                "problem": f"allowlist 校验未过：{exc}", "rows": []}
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
            # #182: the git **reference** a project declares. Carried through the
            # reader (not re-read from the file) so the credential section and the
            # project table cannot disagree about what was saved.
            "credentials": dict(entry.get("credentials") or {}),
        })
    return {"ok": True, "problem": "", "path": rel, "rows": rows}


def models(doc: dict, doc_problem: str) -> dict:
    """The declared model table, named and read through the one parser.

    ``pick_worker_model.load_profiles`` is reused rather than re-implemented: it
    already owns "what a valid table is" and degrades to the built-in default
    with a WARN. The page shows the declared path *and* the rotation in force, so
    "declared but unreadable" cannot look like "declared and used".
    """
    from . import pick_worker_model

    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                    or (doc.get("models") or {}).get("profiles_file") or "").strip()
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
