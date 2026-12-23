"""The one service the CLI and (later) the local UI both call — read-only half.

Why this module exists (#81 里程碑 1, 重设计 cid 7046538907 §3)
------------------------------------------------------------
``#81`` originally proposed a ``workbench.json`` beside ``agent.json``. That is a
second真源: two files, two loaders, two answers about one deployment. The重设计
keeps ``agent.json`` (read by :mod:`super_agent.agent_config`, the one loader)
and adds this service instead — a narrow interface over *that* configuration, so
a page and a command line cannot disagree about what is configured.

Milestone 1 is the read-only half only: ``inspect``, ``validate``, ``init``.
Backup, migration and archive are milestone 2; the UI is milestone 3. Nothing
here writes production configuration — ``init`` writes only into a root the
caller names, and refuses a root that is not empty.

Every function returns a structured dict with the same keys (``ok``, ``code``,
``operation_id``, ``evidence``, ``errors``, ``warnings``) so a caller never has
to guess what shape came back, and the UI does not invent a second vocabulary.
Nothing here prints: the CLI renders, this module answers.

Two rules carried from the重设计 and enforced here rather than documented:

* **No credential value, ever.** ``inspect`` names the source (the env variable,
  or the file with the workbench prefix stripped). A caller that needs the value
  asks :mod:`super_agent.github.token`.
* **A found path is not a validated path.** ``inspect`` reports what resolves;
  ``validate`` says whether a candidate document may be saved. They are separate
  calls because milestone 4's write path must run ``validate`` *before* saving,
  and a single "check" that both reports and approves is how a half-valid file
  gets written.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import (
    agent_config,
    agent_config_view,
    workbench_archive,
    workbench_backup,
    workbench_layout,
    workbench_migration,
    workbench_result,
    workbench_root,
    workbench_trash,
)

#: The layout and the floor documents live in :mod:`super_agent.workbench_layout`
#: (QA 7246069904 P1-3): a writer's subject, not a reader's. Re-exported so the
#: service and its callers keep one import.
DIRS = workbench_layout.DIRS
REQUIRED_DIRS = workbench_layout.REQUIRED_DIRS
CONFIG_REL = workbench_layout.CONFIG_REL

#: The answer shape has one definition, in :mod:`super_agent.workbench_result`
#: (里程碑 2a): backup needs it too, and this module imports the backup writer,
#: so the factory cannot keep living here without a cycle.
_result = workbench_result.result


# ------------------------------------------------------------------ inspect
def inspect(root=None, *, env=None, inferred=None, engine_config=None,
            engine_config_source="") -> dict:
    """What this deployment resolves to. Read-only; never raises for a bad root.

    A missing root is a *result* (``ok=False``, ``code=root_missing``), not an
    exception: ``inspect`` is the call a page makes on startup, and a page that
    throws instead of rendering "not configured" is a page nobody can use to fix
    it. Commands that must not run without a root check ``ok`` themselves.

    ``engine_config`` is the launcher's ``--config``/startup path (engine source contract). When
    absent the actual engine file is ``<root>/engine.json``; the evidence carries
    the path label, the raw document and the load source so the write service,
    the port section and the exporter read one answer.
    """
    try:
        # ``inferred`` is the caller's *runtime* root (that is the thing it can
        # name); the workbench above it is derived here, so the evidence check
        # happens in one place -- ``infer_from_runtime`` -- rather than twice.
        # Public API (#147 QA round 2, P1): reaching for ``_workbench_keys()``
        # made a private name part of another module's contract.
        named, legacy = agent_config.workbench_keys()
        resolved, source = workbench_root.resolve_root(
            root, env=env, named=named, legacy=legacy,
            inferred=workbench_root.infer_from_runtime(
                inferred, checkout=agent_config.CHECKOUT))
    except workbench_root.WorkbenchRootMissing as exc:
        return _result("inspect", ok=False, code="root_missing", errors=[str(exc)])
    warnings: list[str] = []
    if source == "inferred":
        # The one WARN the reverse inference owes: it answered without being
        # told, so the operator must know which directory it picked.
        warnings.append(workbench_root.inferred_warning(resolved))
    cfg_path = resolved / CONFIG_REL
    evidence = {
        "root": str(resolved),
        "root_source": source,
        "config_path": str(cfg_path),
        "config_exists": cfg_path.is_file(),
        "revision": workbench_root.revision(cfg_path),
        "dirs": {},
        "schema_version": None,
        "projects": 0,
        "token": {},
    }
    for name in DIRS + tuple(d for d in REQUIRED_DIRS if d not in DIRS):
        evidence["dirs"][name] = (resolved / name).is_dir()
    for name in REQUIRED_DIRS:
        if not evidence["dirs"].get(name):
            warnings.append(f"缺目录 {name}/：内容缺＝没装好（重设计 §2 启动顺序第 4 步）")
    doc: dict = {}
    if cfg_path.is_file():
        try:
            doc = agent_config.peek(cfg_path)
        except agent_config.AgentConfigError as exc:
            return _result("inspect", ok=False, code="config_unreadable",
                           evidence=evidence, errors=[str(exc)], warnings=warnings)
        evidence["schema_version"] = doc.get("schema_version")
        evidence["projects"] = len(_project_table(doc))
    else:
        warnings.append(f"{CONFIG_REL} 不存在：工作台未初始化，跑 init --root <path>")
    # The recycle bin is not a layout entry since #151: its address is
    # configurable and may sit outside the root, so it gets its own field with
    # the source that answered. Left in ``dirs`` it would make an external bin
    # read as "缺目录 trash/" in every overview.
    bin_path, bin_source = workbench_layout.trash_dir(resolved, doc)
    evidence["trash"] = {"path": str(bin_path), "source": bin_source,
                         **workbench_trash.probe(bin_path)}
    if evidence["trash"]["problem"] and bin_source == workbench_trash.SOURCE_CONFIG:
        # A **configured** address that cannot be used is a WARN (判据 5): the
        # operator named this directory, so its absence is a mistake to report.
        # The default address is not: a workbench that never configured one and
        # has not used the bin yet is the normal state, and warning about it would
        # make every fresh deployment's ``inspect`` exit 1.
        warnings.append(evidence["trash"]["problem"])
    evidence["token"] = _token_source(resolved, doc, env)
    evidence["redacted"] = agent_config_view.describe_redacted(
        agent_config, doc=doc, config_path=cfg_path, root=resolved)
    from . import workbench_engine_config as engine_cfg_mod

    engine_cfg = engine_cfg_mod.resolve(
        resolved, explicit=engine_config, source=engine_config_source)
    evidence["engine_config"] = engine_cfg
    evidence["engine_config_path"] = engine_cfg["path"]
    evidence["engine_config_source"] = engine_cfg["source"]
    evidence["engine_document"] = dict(engine_cfg["document"])
    if engine_cfg["problem"]:
        warnings.append(engine_cfg["problem"])
    from . import workbench_ui_legacy

    warnings.extend(workbench_ui_legacy.warnings_for_doc(
        engine_cfg["document"], resolved))
    return _result("inspect", evidence=evidence, warnings=warnings)


def _token_source(root: Path, doc: dict | None = None, env=None) -> dict:
    """Which credential source is configured — the *source*, never the value.

    ``configured`` means "a value is reachable", checked without reading it into
    this module: the env variable's presence, or the file's size. A zero-byte
    token file is not configured, and reporting it as configured is how an
    anonymous run gets described as authenticated.

    The file is read from ``doc`` when the caller inspecting a root supplies it:
    falling back to the ambient loader here named *this* checkout's
    ``auth/github.env`` while describing somebody else's workbench (measured).
    A relative path is resolved against the root; nothing is expanded against
    the process working directory.

    ``env`` is honoured, ``{}`` included (QA 7245728744 P1-2): it used to reach
    ``resolve_root`` only, so every ``inspect(..., env={})`` read the real
    ``os.environ`` and the test isolation was fiction. ``{GITHUB_TOKEN: "x"}``
    must report present and ``{}`` must report absent — that is what the
    parameter means.
    """
    environ = os.environ if env is None else env
    env_name, token_file = agent_config.token_source()
    if doc is not None:
        github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
        env_name = str(github.get("token_env") or env_name)
        token_file = str(github.get("token_file") or "").strip()
    path = Path(token_file).expanduser() if token_file else root / "auth" / "github.env"
    if not path.is_absolute():
        path = root / path
    present_env = bool(str(environ.get(env_name) or "").strip())
    size = path.stat().st_size if path.is_file() else 0
    return {"env": env_name, "env_present": present_env,
            "file": str(path), "file_bytes": size,
            "configured": present_env or size > 0}


def _project_table(doc: dict) -> dict:
    """``name -> owner/repo`` from ``doc`` alone, without the ambient loader.

    ``agent_config.projects()`` answers for the ambient deployment; a service
    inspecting a root it was handed must answer from that root's document. Same
    two layers, same normalisation (lower-cased name, blank dropped) -- the
    loader's own rule, applied to this document instead of the cached one.
    """
    table = ((doc or {}).get("github") or {}).get("projects") or {}
    if not isinstance(table, dict):
        return {}
    return {str(k).lower(): str(v) for k, v in table.items() if str(v).strip()}


# ----------------------------------------------------------------- validate
def validate(candidate, *, schema_version=None, path="config/agent.json") -> dict:
    """May ``candidate`` be the private **agent** document? Answers, does not save.

    Shared with ``agent_config.load``/``peek`` and config import: the engine's
    ``config.validate`` is the wrong schema for this file (#F-01), so the
    independent agent validator is the one gate here.
    """
    from . import agent_config_validation as validation

    if not isinstance(candidate, dict):
        return _result("validate", ok=False, code="schema_invalid",
                       errors=[f"顶层应是 JSON 对象，实际是 {type(candidate).__name__}"])
    checked = candidate
    if schema_version is not None and schema_version != agent_config.SCHEMA_VERSION:
        checked = {**candidate, "schema_version": schema_version}
    report = validation.validate(checked, path=path)
    evidence = {"schema_version": candidate.get("schema_version"),
                "merged_keys": sorted(candidate)}
    warnings = list(report["warnings"]) + [
        item["message"] for item in report["legacy"]]
    if not report["ok"]:
        code = "schema_invalid" if any(
            "：schema_version" in line for line in report["errors"]) \
            else "config_invalid"
        return _result("validate", ok=False, code=code, evidence=evidence,
                       errors=list(report["errors"]), warnings=warnings)
    evidence["private_sections"] = list(report["private_sections"])
    evidence["revision_candidate"] = _candidate_revision(candidate)
    return _result("validate", evidence=evidence, warnings=warnings)


def _candidate_revision(candidate: dict) -> str:
    """The revision the document *would* have — stable for the same content.

    Sorted keys and no whitespace, so two callers that build the same mapping in
    a different order compute the same revision and a spurious conflict is not
    reported as a concurrent edit.
    """
    import hashlib

    raw = json.dumps(candidate, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:workbench_root.REVISION_CHARS]


# --------------------------------------------------------------------- init
def init(root=None, *, force: bool = False) -> dict:
    """Create the skeleton a fresh workbench needs. Never overwrites a file.

    Refuses a root that already holds a ``config/agent.json`` unless ``force``
    — "init wrote over my configuration" is unrecoverable from inside the tool,
    and the caller who wants that can delete the file deliberately.

    Writes only inside ``root``. Nothing is created under this checkout, and no
    token is written: ``auth/`` is created empty, because a credential is the
    user's to place (docs/auth.md).
    """
    explicit = workbench_root.normalize(root)
    if not explicit:
        return _result("init", ok=False, code="root_required",
                       errors=[("init 需要一个空目录：--root <path>（"
                                f"或先设 ${workbench_root.WORKBENCH_ENV}）")])
    target = Path(explicit).resolve()
    cfg_path = target / CONFIG_REL
    if cfg_path.exists() and not force:
        return _result("init", ok=False, code="already_initialized",
                       evidence={"root": str(target), "config_path": str(cfg_path)},
                       errors=[(f"{cfg_path} 已存在：init 不覆盖已有配置"
                                "（确要重建请加 --force）")])
    try:
        written = workbench_layout.write_skeleton(target)
    except OSError as exc:
        # Fail loudly with the directory named: a half-built workbench that
        # reports success is what makes the next command fail far from here.
        return _result("init", ok=False, code="write_failed",
                       evidence={"root": str(target)},
                       errors=[f"写 {target} 失败：{type(exc).__name__}: {exc}"])
    created = written["created"]
    evidence = {"root": str(target), "created": created,
                "config_path": str(cfg_path),
                "revision": workbench_root.revision(cfg_path)}
    return _result("init", evidence=evidence)


# ------------------------------------------------------------------- backup
#: ``backup_create``/``backup_verify`` are re-exported from
#: :mod:`super_agent.workbench_backup`: the重设计 keeps them in *this* service so
#: a page and a command cannot disagree, and the file that grows with each new
#: backup feature is that one, not this facade (#81 里程碑 2a, §3.1).
backup_create = workbench_backup.backup_create
backup_verify = workbench_backup.backup_verify

#: Same pattern for migration (里程碑 2b-1): §3 keeps every operation in this one
#: service, and the file that grows per migration feature is
#: :mod:`super_agent.workbench_migration`, not this facade.
migration_preview = workbench_migration.migration_preview
migration_apply = workbench_migration.migration_apply

#: Same pattern for archive (里程碑 2b-2, §7), plus #161's retention pair — the
#: only calls here that delete an archived batch or a backup package.
archive_scan = workbench_archive.archive_scan
archive_apply = workbench_archive.archive_apply
archive_scan_expired = workbench_archive.archive_scan_expired
archive_prune = workbench_archive.archive_prune
backup_plan = workbench_backup.backup_plan
backup_prune = workbench_backup.backup_prune

__all__ = ["CONFIG_REL", "DIRS", "REQUIRED_DIRS", "archive_apply", "archive_prune",
           "archive_scan", "archive_scan_expired", "backup_create", "backup_plan",
           "backup_prune", "backup_verify", "init", "inspect", "migration_apply",
           "migration_preview", "validate"]
