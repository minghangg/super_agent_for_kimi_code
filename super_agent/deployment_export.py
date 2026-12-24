"""``deployment export``: one workbench, many projects, one auditable package (P2-1).

Why this module exists
----------------------
The existing backup (:mod:`super_agent.workbench_backup_create`) copies one root
into one payload directory. A **migration** has a different shape, and the shape
is the requirement::

    control/                 config, engine.json, allowlist, repo rules
    projects/<key>/runtime/  one directory per project, nothing merged
    auth-payload.json        only with ``--include-auth``; base64, never plain

What this module does **not** do: copy GitHub issues or comments (the tracker is
the source of truth, not workbench data), resurrect liveness claims
(``health.json``, ``engine.pid``, ``*.lock``), or merge two projects into one
``project_root``. Each is a documented refusal in
:mod:`super_agent.deployment_select` or a structural rule below.

Reuse, not re-implementation: control selection is
:func:`super_agent.workbench_backup_plan.walk`, the per-project rule is
:mod:`super_agent.deployment_select`, the digest is
:func:`super_agent.workbench_backup_create.sha256_file`, the liveness answer is
:func:`~super_agent.workbench_backup_create.live_engine`, and the manifest is
:mod:`super_agent.deployment_manifest`.

The write is staged: built under ``.stage-<name>``, manifest written, every
digest re-read from the staging copy, then renamed. A copy that silently
truncated would otherwise describe bytes the package does not hold.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from . import deployment_export_prep as prep
from . import deployment_manifest as manifest_mod
from . import deployment_select as select_mod
from .workbench_backup_create import live_engine, sha256_file
from .workbench_backup_plan import walk
from .workbench_result import result

#: Package directory prefix; the timestamp sorts and the operation id ties the
#: directory to the result that reported it.
PKG_PREFIX = "wb-deploy-"

#: The staging prefix. Renamed only after the manifest exists and hashes re-read.
STAGE_PREFIX = ".stage-"

#: Retention defaults, in days (P2-1 任务卡 §2).
DEFAULT_HISTORY_DAYS = 30
DEFAULT_ARTIFACT_DAYS = 7


class ExportRefused(RuntimeError):
    """The package cannot be taken consistently; nothing is written."""

    def __init__(self, message: str, *, code: str, evidence: dict | None = None):
        super().__init__(message)
        self.code = code
        self.evidence = evidence or {}


def control_files(root: Path) -> tuple[list[str], list[dict]]:
    """``(included, excluded)`` for the control payload: config, rules, allowlist.

    ``walk(..., mode="config_only")`` answers "what is configuration" for a
    *backup*, and a backup leaves ``rules/`` out (they live in the repository). A
    migration package is the opposite -- the rules are what a new machine reads --
    so the repo tree is added explicitly here rather than widening the backup's
    scope table.
    """
    included, _dirs, excluded = walk(root, mode="config_only")
    rows = [{"path": p, "reason": r} for p, r in excluded]
    seen = set(included)
    rules = root / "rules"
    if rules.is_dir():
        for path in sorted(rules.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel not in seen:
                included.append(rel)
                seen.add(rel)
    keep = []
    for rel in sorted(included):
        rule = select_mod.excluded_rule(rel)
        if rule:
            rows.append({"path": rel, "reason": rule})
            continue
        rule = select_mod.content_rule(root / rel)
        if rule:
            rows.append({"path": rel, "reason": rule})
            continue
        keep.append(rel)
    return keep, rows


def _auth_payload(root: Path, package: Path) -> dict:
    """Base64 of ``auth/`` when asked for; the manifest records counts and a digest.

    Reused from :func:`super_agent.workbench_config_io.auth_payload`, which
    already encodes rather than prints. The value never enters the manifest: only
    the file count, the base names, and one digest over the encoded blob.
    """
    from . import workbench_config_io

    files, warnings = workbench_config_io.auth_payload(root)
    if not files:
        return {"files": 0, "names": [], "sha256": "", "warnings": warnings}
    blob = json.dumps(files, ensure_ascii=False, sort_keys=True).encode("utf-8")
    path = package / manifest_mod.AUTH_NAME
    path.write_bytes(blob)
    return {"files": len(files),
            "names": sorted(Path(k).name for k in files),
            "sha256": manifest_mod.digest_of(path),
            "warnings": warnings}


def _verify_stage(stage: Path, manifest: dict) -> None:
    """Re-read every written file's digest before the rename."""
    for row in manifest.get("files") or []:
        path = stage / row["path"]
        if not path.is_file():
            raise ExportRefused(f"staging 后缺文件：{row['path']}",
                                code="stage_mismatch")
        actual = sha256_file(path)
        if actual != row["sha256"]:
            raise ExportRefused(
                f"staging 后 hash 不符：{row['path']}（{row['sha256']} ≠ {actual}）",
                code="stage_mismatch")


def _reason_counts(rows) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    return counts


def _auth_section(base: Path, stage: Path, include_auth: bool,
                  warnings: list[str]) -> dict:
    """The ``auth`` manifest block; appends the warnings it implies."""
    auth = {"files": 0, "names": [], "sha256": "", "warnings": []}
    if include_auth:
        auth = _auth_payload(base, stage)
        warnings.extend(auth.get("warnings") or [])
        if auth["files"]:
            warnings.append(
                f"包内含 auth 文件 {auth['files']} 个（base64，"
                f"{manifest_mod.AUTH_NAME}）：用完请删除本包")
    elif (base / "auth").is_dir():
        warnings.append("auth/ 未纳入（未指定 --include-auth）：新机需手工补齐")
    return auth


def _build_stage(base: Path, stage: Path, *, mode: str, include_auth: bool,
                 include_sensitive: bool = False, env=None,
                 history_days: int, artifact_days: int, history_cutoff: float,
                 artifact_cutoff: float, now: float, op_id: str,
                 warnings: list[str]) -> tuple[dict, dict, list[dict]]:
    """Write the payload and the manifest under ``stage``; verify the digests.

    Returns ``(manifest, auth, projects)`` so the caller can report counts. Every
    failure raises, and the caller discards the staging directory: a half-built
    package that reports success is the one outcome a migration cannot afford.
    """
    stage.mkdir(parents=True)
    doc = prep.source_doc(base)
    from . import workbench_engine_config as engine_mod

    control, control_excluded = control_files(base)
    files, excluded, active_allow = prep.control_payload(
        base, stage, control, control_excluded, doc, engine_mod.resolve(base),
        env=env, include_sensitive=include_sensitive, warnings=warnings)
    try:
        proj_files, proj_excluded, projects = select_mod.projects_section(
            base, stage, mode=mode, history_cutoff=history_cutoff,
            artifact_cutoff=artifact_cutoff, doc=doc, allowlist=active_allow)
    except ValueError as exc:
        # The project layer refuses with ``ValueError`` (a missing rules_root, a
        # spec that cannot be built). It is a refusal, not a crash: the caller
        # reports it like every other one, and the staging tree is discarded.
        raise ExportRefused(str(exc), code="project_layer",
                            evidence={"root": str(base)}) from None
    files.extend(proj_files)
    excluded.extend(proj_excluded)
    auth = _auth_section(base, stage, include_auth, warnings)

    manifest = manifest_mod.build(
        operation_id=op_id,
        created_at=manifest_mod.iso(now),
        mode=mode,
        source=manifest_mod.source(base),
        window=manifest_mod.retention(history_days, artifact_days, now),
        projects=projects,
        files=files,
        excluded=excluded,
        auth=auth,
    )
    manifest_mod.write(stage, manifest)
    _verify_stage(stage, manifest)
    return manifest, auth, projects


def _refusal(base: Path, mode: str, holder: dict):
    """The result to return instead of writing, or ``None`` when it may proceed."""
    if holder and mode == "full":
        return result("deployment_export", ok=False, code="engine_live",
                      evidence={"root": str(base), "holder": holder},
                      errors=[(f"引擎在跑（pid={holder['pid']}，{holder['path']}）："
                               "此时的全量导出是撕裂态，拒绝产出「完整」包。"
                               "停引擎后重跑，或用 mode=config_only 只导出配置")])
    if mode not in ("full", "config_only"):
        return result("deployment_export", ok=False, code="bad_mode",
                      errors=[f"mode 只能是 full/config_only，实际 {mode!r}"])
    return None


def _window_refusal(history_days, artifact_days):
    """The result for an illegal retention window, or ``None``."""
    for label, days in (("history_days", history_days),
                        ("artifact_days", artifact_days)):
        if not isinstance(days, int) or isinstance(days, bool) or days < 0:
            return result("deployment_export", ok=False, code="bad_window",
                          errors=[f"{label} 必须是非负整数，实际 {days!r}"])
    return None


def _shared_refusal(base: Path, mode: str):
    """The result for a multi-project deployment with one runtime root, or ``None``."""
    roots = select_mod.project_roots(base)
    shared = select_mod.shared_runtime_problem(roots)
    if not (shared and mode == "full"):
        return None
    return result("deployment_export", ok=False, code="shared_runtime_root",
                  evidence={"projects": {k: str(v) for k, v in roots.items()}},
                  errors=[shared])


def _preflight(base: Path, mode: str, history_days, artifact_days):
    """The first refusal ``export`` would return, or ``None``."""
    for refusal in (_refusal(base, mode, live_engine(base)),
                    _window_refusal(history_days, artifact_days),
                    _shared_refusal(base, mode)):
        if refusal is not None:
            return refusal
    return None


def _write_package(base: Path, final: Path, stage: Path,
                   **kwargs) -> tuple[dict | None, dict | None]:
    """Build under ``stage``, then rename to ``final``; a failure leaves nothing.

    Returns ``(failure_result, None)`` or ``(None, built)`` -- the caller has to
    report a failure verbatim and only reads ``built`` when there is no failure.
    """
    try:
        manifest, auth, projects = _build_stage(base, stage, **kwargs)
        os.replace(stage, final)
    except ExportRefused as exc:
        shutil.rmtree(stage, ignore_errors=True)
        return result("deployment_export", ok=False, code=exc.code,
                      evidence=exc.evidence, errors=[str(exc)]), None
    except OSError as exc:
        shutil.rmtree(stage, ignore_errors=True)
        return result("deployment_export", ok=False, code="write_failed",
                      evidence={"root": str(base), "target": str(final)},
                      errors=[f"写迁移包失败（{stage}）：{type(exc).__name__}: {exc}"]), None
    return None, {"manifest": manifest, "auth": auth, "projects": projects}


def _targets(base: Path, out, now: float, op_id: str) -> tuple[Path, Path]:
    """``(final, stage)`` package directories: timestamped, then the stage beside it."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    final = (Path(out) if out else base / "backups") / f"{PKG_PREFIX}{stamp}-{op_id}"
    return final, final.with_name(f"{STAGE_PREFIX}{final.name}")


def _mode_warnings(mode: str) -> list[str]:
    """What the caller must be told about the mode it asked for."""
    if mode == "config_only":
        return ["config_only：只导出控制面（配置与规则），运行态未纳入"]
    return []


def export(root, *, out=None, mode: str = "full", include_auth: bool = False,
           include_sensitive: bool | None = None, env=None,
           history_days: int = DEFAULT_HISTORY_DAYS,
           artifact_days: int = DEFAULT_ARTIFACT_DAYS,
           clock=time.time) -> dict:
    """Build a migration package for ``root``; returns the service result shape.

    ``mode``: ``full`` refuses while an engine holds the root
    (``code=engine_live``) and ``config_only`` takes the control payload alone,
    saying so (``code=config_only``). There is no silent "full" fallback: a
    package that claims completeness while holding a torn runtime is worse than a
    refusal, because the next ``verify`` passes against the torn bytes.

    ``include_auth`` is the **only** switch that makes this function read
    ``auth/``. The payload is base64 and the manifest carries counts and a digest,
    never a value or a per-file length.
    """
    base = Path(root)
    if not base.is_dir():
        return result("deployment_export", ok=False, code="root_missing",
                      errors=[f"工作台根不存在或不是目录：{base}"])
    refusal = _preflight(base, mode, history_days, artifact_days)
    if refusal is not None:
        return refusal

    sensitive = bool(include_auth) if include_sensitive is None         else bool(include_sensitive)
    if sensitive:
        include_auth = True
    now = float(clock())
    op_id = result("deployment_export")["operation_id"]
    final, stage = _targets(base, out, now, op_id)
    warnings = _mode_warnings(mode)
    failure, built = _write_package(
        base, final, stage, mode=mode, include_auth=include_auth,
        include_sensitive=sensitive, env=env,
        history_days=history_days, artifact_days=artifact_days,
        history_cutoff=now - int(history_days) * 86400,
        artifact_cutoff=now - int(artifact_days) * 86400,
        now=now, op_id=op_id, warnings=warnings)
    if failure is not None:
        return failure
    evidence = manifest_mod.evidence(base, final, mode, built["manifest"],
                                     built["auth"], built["projects"])
    return result("deployment_export", code=mode, evidence=evidence,
                  operation_id=op_id, warnings=warnings)


def verify(package) -> dict:
    """Forwarder: the manifest verifier (tamper, missing, unlisted)."""
    return manifest_mod.verify(Path(package))


__all__ = [
    "DEFAULT_ARTIFACT_DAYS",
    "DEFAULT_HISTORY_DAYS",
    "ExportRefused",
    "PKG_PREFIX",
    "STAGE_PREFIX",
    "control_files",
    "export",
    "verify",
]
