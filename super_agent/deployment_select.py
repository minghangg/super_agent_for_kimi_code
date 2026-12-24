"""Which files of a project's runtime root a migration package carries (P2-1).

Why this module exists
----------------------
:mod:`super_agent.deployment_export` writes the package; deciding *what goes in
it*, and writing exactly that list, is a separate question with its own
three-way rule, and keeping both in one file pushed it past the 300-line target.
The seam is real: this module takes a runtime root and two cutoffs, answers with
relative paths, and copies those paths -- it never builds, reads, or verifies the
manifest document itself (:mod:`super_agent.deployment_manifest` does that).

Three classes, three rules
--------------------------
* **current state** (:data:`CURRENT_FILES`) -- copied whole, whatever its age.
  A package is only usable if these describe the deployment as it is now.
* **history** (:data:`HISTORY_DIRS` plus any ``*.jsonl`` stream) -- only rows
  whose timestamp is inside ``history_days``.
* **artifacts** (:data:`ARTIFACT_DIRS`) -- only files whose mtime is inside
  ``artifact_days``.

Everything else under the runtime root is copied whole and named in the
manifest, because it carries no timestamp contract: a silent copy is
indistinguishable from an oversight, and a silent drop loses a file the restore
needs.

What is never copied, and why it is a rule here rather than a filter later
-----------------------------------------------------------------------
``health.json``/``run_heartbeat.json`` are a dead process's last words,
``engine.pid``/``wss_bus.pid``/``*.lock`` are a live claim that would make the
next engine refuse to start, and ``allowlist.last-good`` is a cache. Restoring
any of them turns "the process is gone" into "the process claims to be running".
The names live in one table so the writer and the verifier cannot disagree.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import deployment_manifest as manifest_mod
from . import deployment_rules
from .deployment_identity import source_identity
from .workbench_backup_plan import is_excluded, scan_file

#: Streams that are history: filtered by ``history_days``.
HISTORY_DIRS = ("handoff", "ledger", "events", "logs")

#: Directories an artifact may live under: filtered by ``artifact_days``.
ARTIFACT_DIRS = ("artifacts", "reports", "pages")

#: Current state: copied whole, whatever its age.
CURRENT_FILES = ("index.json", "outbox_state.json", "cursor.json",
                 "requirements.json", "sessions.json", "issue_sessions.json",
                 "counters.json", "source_identity.json")

#: Never packaged, with the reason the manifest prints.
EXCLUDED_NAMES = {
    "health.json": "liveness",
    "run_heartbeat.json": "liveness",
    "engine.pid": "live_claim",
    "wss_bus.pid": "live_claim",
    "allowlist.last-good": "regenerable",
    ".migrating": "interrupted_migration",
}

#: Suffixes never packaged.
EXCLUDED_SUFFIXES = {".lock": "live_claim", ".tmp": "scratch", ".bak": "scratch"}


def excluded_rule(rel: str, name: str = "") -> str:
    """The reason ``rel`` is not packaged, or ``""`` when it may be.

    One function, so the export walk and any later verifier ask the same
    question: the backup plan's own rule first (it knows the credential
    directories), then this module's liveness and scratch tables.

    **``cursor.json`` is a deliberate exception** (P2-1 任务卡 §2). The backup
    plan excludes it as ``regenerable`` -- right for a *backup*, whose restore
    can re-read the tracker. A migration package has no such guarantee: it moves
    a deployment to a machine that may never re-walk the same comments, and a
    dropped cursor means every old verdict is re-read as new. The task card names
    it as current state, so it is carried and the exception is stated here rather
    than silently widening the plan's table.
    """
    name = name or Path(rel).name
    if name == "cursor.json":
        return ""
    rule = is_excluded(rel) or EXCLUDED_NAMES.get(name, "")
    if rule:
        return rule
    for suffix, reason in EXCLUDED_SUFFIXES.items():
        if name.endswith(suffix):
            return reason
    return ""


def content_rule(path: Path) -> str:
    """The credential shape a file carries (``content:<rule>``), or ``""``.

    The plan's own scan, so a package and a backup refuse the same carriers. The
    answer never contains the value: the manifest prints the rule name only.
    """
    rule = scan_file(path)
    return f"content:{rule}" if rule else ""


def _stream_row(rel: str, path: Path, cutoff: float
                ) -> tuple[dict | None, dict | None]:
    """JSONL filters rows; other history text uses the file's mtime."""
    if path.suffix != ".jsonl":
        if manifest_mod.keep_path(path, cutoff):
            return {"path": rel, "filter": ""}, None
        return None, {"path": rel, "reason": "older_than_history"}
    kept, dropped = manifest_mod.filter_jsonl(path, cutoff)
    if not dropped:
        return {"path": rel, "filter": ""}, None
    note = {"path": f"{rel}#{dropped}rows", "reason": "older_than_history"}
    if not kept:
        return None, note
    return {"path": rel, "filter": "history"}, note


def _classify(path: Path, root: Path, *, history_cutoff: float,
              artifact_cutoff: float) -> list[dict]:
    """The rows for one file: one file row, one excluded row, or both/neither.

    Order matters and is the rule's order: a liveness/scratch name or a
    credential carrier is refused before the retention classes look at it, so a
    file cannot enter the package by also having a recent mtime.
    """
    rel = path.relative_to(root).as_posix()
    name, top = path.name, rel.split("/", 1)[0]
    rule = excluded_rule(rel, name) or content_rule(path)
    if rule:
        return [{"path": rel, "reason": rule}]
    if name in CURRENT_FILES and "/" not in rel:
        return [{"path": rel, "filter": ""}]
    if top in ARTIFACT_DIRS:
        if manifest_mod.keep_path(path, artifact_cutoff):
            return [{"path": rel, "filter": ""}]
        return [{"path": rel, "reason": "older_than_artifacts"}]
    if top in HISTORY_DIRS or name.endswith(".jsonl"):
        file_row, note = _stream_row(rel, path, history_cutoff)
        return [row for row in (file_row, note) if row]
    return [{"path": rel, "filter": ""}]


def select(runtime, *, history_cutoff: float, artifact_cutoff: float
           ) -> tuple[list[dict], list[dict]]:
    """``(files, excluded)`` for one project's runtime root.

    ``files`` rows are ``{"path", "filter"}``: ``filter`` is ``"history"`` for a
    stream whose old rows must be rewritten out at copy time, ``""`` otherwise.
    The row list is not just "which files" but "what to do with each", because a
    history stream that keeps *some* rows cannot be copied whole -- the first
    version listed it and copied every byte, so a 90-day-old row survived a
    30-day window while the manifest claimed the window was applied.

    ``excluded`` is ``[{"path", "reason"}]`` with a ``/``-joined path relative to
    ``runtime``; a stream whose rows were partly dropped also records
    ``"<rel>#Nrows"`` with reason ``older_than_history``.
    """
    root = Path(runtime)
    if not root.is_dir():
        return [], [{"path": ".", "reason": "runtime_missing"}]
    files: list[dict] = []
    excluded: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        for row in _classify(path, root, history_cutoff=history_cutoff,
                             artifact_cutoff=artifact_cutoff):
            (excluded if "reason" in row else files).append(row)
    return files, excluded


def project_roots(root: Path, doc: dict | None = None) -> dict[str, Path]:
    """``{project key: its runtime root}``, one entry per project, never merged.

    Read from the project allowlist's keys, falling back to the workbench
    document's ``github.projects`` table. Each project's own
    ``<root>/projects/<key>/runtime`` wins; a deployment that keeps its state at
    ``<root>/data`` gets that root **only when it has a single project**. Two
    projects sharing one state root have no per-project answer, and inventing one
    would be the "合成一个 project_root" the task card forbids -- such a
    deployment is reported by :func:`shared_runtime_problem` instead.
    """
    from . import agent_config, allowlist, workbench_config_projects

    doc = dict(doc) if isinstance(doc, dict) and doc else {}
    config = root / "config" / "agent.json"
    if not doc and config.is_file():
        try:
            doc = agent_config.peek(config)
        except agent_config.AgentConfigError:
            try:
                data = json.loads(config.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            doc = data if isinstance(data, dict) else {}
    keys: list[str] = []
    table = workbench_config_projects.allowlist_path(root, doc)
    if Path(table).is_file():
        try:
            loaded = allowlist.load(table)
        except (OSError, ValueError):
            loaded = None
        if loaded is not None and getattr(loaded, "data", None):
            keys = sorted((loaded.data.get("projects") or {}).keys())
    if not keys:
        keys = sorted(((doc.get("github") or {}).get("projects") or {}).keys())
    out: dict[str, Path] = {}
    for key in keys:
        own = root / "projects" / key / "runtime"
        out[key] = own if own.is_dir() else root / "data"
    return out


def shared_runtime_problem(roots: dict[str, Path]) -> str:
    """Why a multi-project deployment cannot be exported, or ``""``."""
    if len(roots) < 2:
        return ""
    shared = {}
    for key, path in roots.items():
        shared.setdefault(str(path), []).append(key)
    clashes = {p: ks for p, ks in shared.items() if len(ks) > 1}
    if not clashes:
        return ""
    detail = "；".join(f"{p} 被 {', '.join(ks)} 共用" for p, ks in sorted(clashes.items()))
    return ("多个项目共用一个 runtime_root，无法按项目独立导出（禁止合成 project_root）："
            + detail + "。请先给每个项目配置 <root>/projects/<key>/runtime")


def copy_selected(source_root: Path, target_root: Path, rels,
                  *, prefix: str = "",
                  history_cutoff: float | None = None) -> list[dict]:
    """Copy ``rels`` under ``target_root``; return the manifest entries.

    A ``{"filter": "history"}`` row is rewritten with only the rows inside
    ``history_cutoff``: listing it and copying every byte is how a 90-day-old row
    survived a 30-day window. ``prefix`` is the package-relative directory, which
    is what a verifier resolves against -- recording the source-relative path was
    how staging verification asked for ``allowlist.json`` at the package root and
    found nothing. The digest comes from the destination, so a file that changed
    mid-copy hashes to what the package holds (the backup writer's rule).
    """
    entries: list[dict] = []
    for item in rels:
        if isinstance(item, dict):
            rel, mode = item["path"], item.get("filter") or ""
        else:
            rel, mode = item, ""
        source = source_root / rel
        target = target_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == "history" and history_cutoff is not None:
            target.write_text(manifest_mod.filtered_rows(source, history_cutoff),
                              encoding="utf-8")
        else:
            shutil.copyfile(source, target)
        recorded = f"{prefix}/{rel}" if prefix else rel
        entries.append(manifest_mod.entry(target, recorded))
    return entries


def _project_layer(base: Path, stage: Path, key: str,
                   allowlist: dict | None = None) -> tuple[dict, list[dict]]:
    """Stage ``projects/<key>/spec.json`` and its rules; ``ValueError`` names the key.

    :func:`deployment_rules.export_project` already refuses a missing layer; the
    key is added here because the caller reports one project, and a message that
    does not say which project failed sends the operator to the whole table.
    """
    try:
        return deployment_rules.export_project(base, stage, key, allowlist=allowlist)
    except ValueError as exc:
        raise ValueError(f"项目 {key!r} 的 spec/rules 导出失败：{exc}") from None


def projects_section(base: Path, stage: Path, *, mode: str,
                     history_cutoff: float, artifact_cutoff: float,
                     doc: dict | None = None, allowlist: dict | None = None
                     ) -> tuple[list[dict], list[dict], list[dict]]:
    """``(files, excluded, projects)`` for every project directory.

    Selection (:func:`select`) and the write of exactly that selection stay in
    one module, so the manifest entry and the bytes copied cannot disagree about
    which rows survived the window.

    The spec and the declared rules are staged for **both** modes: they are
    configuration, and ``config_only`` is the mode taken while an engine is live.
    The runtime payload is the only part ``config_only`` leaves out. A project's
    ``files`` count is every row this section produced for it -- spec, rules and
    runtime -- so the count cannot read as if the layer were not there.
    """
    files: list[dict] = []
    excluded: list[dict] = []
    projects: list[dict] = []
    roots = project_roots(base, doc)
    if allowlist is None:
        try:
            allowlist = json.loads((Path(base) / "allowlist.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            allowlist = None
    for key, runtime in sorted(roots.items()):
        spec, layer_files = _project_layer(base, stage, key, allowlist=allowlist)
        entry = {"key": key, "runtime_root": str(runtime),
                 "source_identity": source_identity(runtime),
                 "spec": f"projects/{key}/spec.json",
                 "rules": spec.get("rules_root") or ""}
        files.extend(layer_files)
        if mode != "full":
            projects.append({**entry, "files": len(layer_files),
                             "config_only": True})
            continue
        rels, proj_excluded = select(
            runtime, history_cutoff=history_cutoff,
            artifact_cutoff=artifact_cutoff)
        target = stage / "projects" / key / "runtime"
        target.mkdir(parents=True, exist_ok=True)
        files.extend(copy_selected(runtime, target, rels,
                                   prefix=f"projects/{key}/runtime",
                                   history_cutoff=history_cutoff))
        projects.append({**entry, "files": len(layer_files) + len(rels)})
        excluded.extend({"path": f"projects/{key}/runtime/{row['path']}",
                         "reason": row["reason"]} for row in proj_excluded)
    return files, excluded, projects


__all__ = [
    "ARTIFACT_DIRS",
    "CURRENT_FILES",
    "EXCLUDED_NAMES",
    "EXCLUDED_SUFFIXES",
    "HISTORY_DIRS",
    "excluded_rule",
    "content_rule",
    "copy_selected",
    "project_roots",
    "projects_section",
    "select",
    "shared_runtime_problem",
    "source_identity",
]
