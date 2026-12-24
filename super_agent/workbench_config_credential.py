"""The ``project_credential_set`` plan: one project's token, written, never echoed (#182).

Why this module exists
----------------------
A project credential is a **value**, not a document, so it cannot ride the
``agent.json`` diff every other write renders. It is the second credential-taking
operation on this page beside the password, which is why it is registered under
``GUARDED_OPERATIONS`` — route-visible, never listed in the page's forms. #182's
boundary is 「只写不读回」: the response says which project, which path and a tail
mask, never the value.

The class answer is ``immediate``: :mod:`super_agent.github.credential` reads the
project file on every request, so a saved credential is in force for the next call
with no restart — unlike ``agent.json``, which the engine reads once at start.

The mask is computed here, from the value **being written**, and the plan's
document stays ``{}`` so no diff row can carry it. A preview that rendered a
before/after diff would print the old secret beside the new one.
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_config_multiwrite as multiwrite
from . import workbench_config_write as writer
from .workbench_config_plan import IMMEDIATE, plan, rel
from .workbench_result import result


def project_dir(root, doc: dict) -> Path:
    """The project-credential directory for ``root``'s deployment document."""
    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    declared = str(github.get("project_credentials_dir") or "").strip()
    if declared:
        path = Path(declared).expanduser()
        return path if path.is_absolute() else Path(root) / path
    token_file = str(github.get("token_file") or "").strip()
    if token_file and Path(token_file).expanduser().is_absolute():
        return Path(token_file).expanduser().parent / "projects"
    return Path(root) / "auth" / "projects"


def project_file(root, doc: dict, project: str) -> Path:
    from . import credential_ref
    from .github import credential as credential_mod

    key = credential_ref.normalize(project)
    return project_dir(root, doc) / f"{key}.env"


def project_credential_set(root, doc: dict, body: dict) -> dict:
    """Set one project's GitHub token. The value never leaves this function.

    ``root`` may be ``None`` when the caller could not resolve a workbench root:
    a named refusal, never ``Path(None)`` — "this deployment has no credential"
    and "this process cannot find the deployment" are different answers.
    """
    from . import credential_ref
    from .github import credential as credential_mod

    if root is None:
        return _refusal("root_missing",
                        [("工作台根未解析，凭据无处可写；先修 $SAFKC_WORKBENCH 或 "
                         "agent.json 的 engine.workbench_root")])
    project = str(body.get("project") or "").strip()
    problem = credential_ref.problem(project)
    if problem:
        return _refusal("project_invalid", [problem])
    value = body.get("token")
    if not isinstance(value, str) or not value.strip():
        return _refusal("token_required",
                        [("project_credential_set 需要 token（明文只在这次请求里用一次）；"
                         "要清除项目凭据请用 project_credential_clear")])
    try:
        path = project_file(root, doc, project)
    except credential_ref.CredentialRefError as exc:
        return _refusal("project_invalid", [str(exc)])
    target = rel(root, path)
    warnings = ["只写不读回：页面与 API 都只给尾 4 位掩码",
                "文件落在 auth/ 下（git 不跟踪），权限尝试收紧为 0600",
                "写入立即生效：下一个 issue_cli／引擎请求就用这把凭据"]
    env_name = str(((doc or {}).get("github") or {}).get("token_env")
                   or "GITHUB_TOKEN")
    found, _probe = credential_mod.probe(path, env_name) if path.is_file() else ("", "")
    existing = {"configured": bool(found), "mask": credential_mod.mask(found)}
    if existing.get("configured"):
        warnings.append(
            "该项目已有凭据（尾 "
            f"{existing.get('mask') or '****'}），本次会**覆盖**它")
    text = credential_mod.file_text(value, env_name=env_name)
    return plan(target=target, document={}, restart=IMMEDIATE, warnings=warnings,
                extra={"project": credential_ref.normalize(project),
                       "mask": credential_mod.mask(value.strip()),
                       "path": target,
                       "replaced": bool(existing.get("configured")),
                       "target": target,
                       # The service writes **these** bytes through the same
                       # snapshot-and-rollback transaction as every other write;
                       # a credential is a value, not a document, so it cannot ride
                       # the JSON diff. Named `credential_files` so the service can
                       # tell this batch apart from a config import's.
                       "credential_files": [{"rel": target, "path": str(path),
                                             "text": text}]})


def project_credential_clear(root, doc: dict, body: dict) -> dict:
    """Remove one project's token file so the project falls back to the global one.

    Deleting rather than blanking: an empty file reads as "missing" anyway, and
    keeping it would leave an operator looking at a file that says nothing and
    concluding the project is configured.
    """
    from . import credential_ref
    from .github import credential as credential_mod

    if root is None:
        return _refusal("root_missing",
                        [("工作台根未解析，凭据无处可删；先修 $SAFKC_WORKBENCH 或 "
                         "agent.json 的 engine.workbench_root")])
    project = str(body.get("project") or "").strip()
    problem = credential_ref.problem(project)
    if problem:
        return _refusal("project_invalid", [problem])
    try:
        path = project_file(root, doc, project)
    except credential_ref.CredentialRefError as exc:
        return _refusal("project_invalid", [str(exc)])
    target = rel(root, path)
    if not path.is_file():
        return plan(target=target, document={}, restart=IMMEDIATE,
                    code="credential_absent",
                    errors=[(f"项目 {credential_ref.normalize(project)} 没有项目级凭据"
                            f"（{target} 不存在）：它现在用的就是全局凭据")])
    return plan(target=target, document={}, restart=IMMEDIATE,
                warnings=["删除后该项目回落到全局凭据（顺序：全局文件 → 环境变量）"],
                extra={"project": credential_ref.normalize(project),
                       "path": target, "clear": True, "target": target,
                       "delete_path": str(path)})


def _refusal(code: str, errors: list[str]) -> dict:
    """A refusal that still names its class (判据 9)."""
    return plan(target="auth/", document={}, restart=IMMEDIATE,
                code=code, errors=errors)


def plan_body(root, made: dict) -> dict:
    """The plan body for a project credential: mask and target, no value (#182).

    A credential is not a JSON document, so there is no per-field diff to render —
    reading ``auth/projects/x.env`` as JSON fails outright. Its "what changes" is
    the masked tail the planner computed plus the project it belongs to.
    """
    made["path"] = str(_target_path(root, made["target"]))
    made["rows"] = []
    made["revision_before"] = ""
    made["revision_after"] = ""
    extra = made.get("evidence") or {}
    if extra.get("delete_path"):
        made["summary"] = f"删除项目 {extra.get('project', '')} 的凭据，回落到全局"
    else:
        made["summary"] = (f"写入项目 {extra.get('project', '')} 的凭据；"
                           f"掩码 {extra.get('mask') or '（未计算）'}")
    from . import workbench_config_response as response

    return result("config_plan", evidence=response.public(made),
                  warnings=made["warnings"])


def apply_plan(root, body_plan: dict, *, restart: str,
               warnings: list[str]) -> dict:
    """Write or delete one project credential inside the batch transaction (#182).

    A credential is bytes, not a document, so a write goes through
    :func:`super_agent.workbench_config_multiwrite.write_many` — one snapshot
    directory, one rollback, the same ``0600`` attempt every ``auth/`` write gets.
    A deletion uses the same journal, so removing a credential is undoable like
    every other write on this page. Neither answer carries a value.
    """
    if body_plan.get("delete_path"):
        return _delete(root, body_plan, restart=restart, warnings=warnings)
    made = multiwrite.write_many(body_plan["credential_files"], root=root,
                                 label="credential-set")
    if not made.get("ok"):
        return result("config_apply", ok=False, code=made["code"],
                      evidence={"target": body_plan["target"],
                                "restart": restart},
                      errors=list(made.get("errors") or []))
    facts = multiwrite.batch_facts(made)
    return result("config_apply", evidence={
        "target": body_plan["target"],
        "path": body_plan["path"],
        "restart": restart,
        "project": body_plan.get("project", ""),
        "mask": body_plan.get("mask", ""),
        "masked": True,
        "replaced": bool(body_plan.get("replaced")),
        "written": facts["written"],
        "snapshot": (made.get("evidence") or {}).get("snapshot", ""),
        "rows": 0,
        "summary": ("已覆盖该项目凭据" if body_plan.get("replaced")
                    else "已写入该项目凭据"),
    }, warnings=warnings + facts["warnings"])


def _delete(root, body_plan: dict, *, restart: str, warnings: list[str]) -> dict:
    """Remove a project credential file inside the same snapshot transaction."""
    target = Path(body_plan["delete_path"])
    try:
        with writer.transaction(target, root=root, label="credential-clear") as journal:
            target.unlink()
    except (writer.WriteError, OSError) as exc:
        return result("config_apply", ok=False, code="write_failed",
                      evidence={"target": body_plan["target"],
                                "restart": restart},
                      errors=[f"删除项目凭据失败：{type(exc).__name__}: {exc}"])
    return result("config_apply", evidence={
        "target": body_plan["target"],
        "path": body_plan["path"],
        "restart": restart,
        "project": body_plan.get("project", ""),
        "cleared": True,
        "snapshot": journal.snapshot_label(),
        "rows": 0,
        "summary": "已删除项目凭据，回落到全局凭据",
    }, warnings=warnings)


def _target_path(root, rel: str) -> Path:
    """The absolute path a plan's root-relative ``target`` names."""
    path = Path(rel)
    return path if path.is_absolute() else Path(root) / path


__all__ = ["apply_plan", "plan_body", "project_credential_clear",
           "project_credential_set", "project_dir", "project_file"]
