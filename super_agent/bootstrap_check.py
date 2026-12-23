"""Read-only checks behind ``python -m super_agent.bootstrap check`` (#P1-3).

``check`` answers one question: **could a real full chain run here, and if not,
what exactly is missing?** It never creates an Issue, a session or a file, so a
clean environment can be measured before anything is written.

The public newcomer and an existing LWA deployment run the *same* checks: the
root is whatever ``--root`` / ``$SAFKC_WORKBENCH`` resolves to, so an existing
deployment is verified rather than rebuilt. Nothing here overwrites a value the
deployment already chose.

Every check returns the same row shape (``name``/``ok``/``detail``/``level``/
``fix``), so a caller renders one table and a test asserts one row. A check that
cannot be performed answers ``ok=False`` with the reason: "could not tell" is
never reported as "fine".

A token **value** is never read into this module. Credential checks ask
:func:`super_agent.github.credential.describe`, which answers "configured, mask,
path" and discards the value.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import agent_config, allowlist as allowlist_mod, package_resources
from . import session_root as session_root_mod
from . import workbench_root

#: Checks in the order a newcomer meets them. A failure early explains later
#: ones, so the report keeps this order instead of sorting by verdict.
ORDER = ("interpreter", "package", "workbench", "agent-config",
         "legacy-ui-engine-keys", "rules", "session-root", "runtime-root",
         "models", "credential", "project", "allowlist")


def _row(name: str, ok: bool, detail: str, fix: str = "",
         level: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": str(detail),
            "level": level or ("ok" if ok else "fail"), "fix": str(fix)}


def _agent_root():
    try:
        return agent_config.root()[0]
    except (agent_config.ConfigError, OSError):
        return None


def check_agent_config(root=None) -> dict:
    """Read-only agent.json audit: unknown keys, private sections, dead keys."""
    from . import agent_config_validation as validation

    base = Path(root) if root is not None else _agent_root()
    path = (base / "config" / "agent.json") if base is not None else None
    if path is None or not path.is_file():
        return _row("agent-config", True, "无 config/agent.json（未初始化）",
                    "python -m super_agent.cli init --root <root>")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _row("agent-config", False,
                    f"{path} 读不出：{type(exc).__name__}: {exc}",
                    f"修复 {path} 的 JSON")
    report = validation.audit(doc, path=path)
    unknown = ", ".join(report.get("unknown_keys") or []) or "无"
    private = ", ".join(report.get("private_sections") or []) or "无"
    legacy = ", ".join(item["key"] for item in report.get("legacy") or []) or "无"
    detail = f"未知键={unknown}；合法私有节={private}；历史死键={legacy}"
    if not report["ok"]:
        return _row("agent-config", False,
                    f"{detail}；错误：{'；'.join(report['errors'][:3])}",
                    f"修 {path} 的未知键/类型（写前备份）")
    if report.get("warnings"):
        return _row("agent-config", True,
                    f"{detail}；{'；'.join(report['warnings'])}",
                    level="warn")
    return _row("agent-config", True, detail)


def check_legacy_ui_keys(root=None) -> dict:
    """N-05: engine legacy UI keys accepted for now, with per-key WARN."""
    from . import workbench_ui_legacy as legacy_mod

    base = Path(root) if root is not None else _agent_root()
    path = (base / "engine.json") if base is not None else None
    if path is None or not path.is_file():
        return _row("legacy-ui-engine-keys", True, "engine.json 不存在：无旧 UI 键")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _row("legacy-ui-engine-keys", False,
                    f"{path} 读不出：{type(exc).__name__}: {exc}", f"修复 {path}")
    lines = legacy_mod.warnings_for_doc(doc, base)
    if not lines:
        return _row("legacy-ui-engine-keys", True, "无 workbench_ui 历史死键")
    return _row("legacy-ui-engine-keys", True, "；".join(lines),
                fix=legacy_mod.migrate_command(base), level="warn")


def check_interpreter() -> dict:
    """Python version and the package import that every later step needs."""
    version = f"{sys.version_info.major}.{sys.version_info.minor}." \
              f"{sys.version_info.micro}"
    return _row("interpreter", True, f"{sys.executable} Python {version}")


def check_package() -> dict:
    """The wheel's shipped resources: charters and both launcher templates."""
    report = package_resources.health()
    if report["ok"]:
        return _row("package", True,
                    f"root={report['root']} source={report['source']} "
                    f"rules={report['rules']}")
    return _row("package", False,
                f"安装不完整：{'; '.join(report['problems'])}",
                "重装 wheel（pip install <wheel>），或设 SAFKC_CHECKOUT=<检出目录>")


def check_workbench() -> dict:
    """The workbench root and the private document inside it."""
    try:
        root, source = agent_config.root()
    except workbench_root.WorkbenchRootMissing as exc:
        return _row("workbench", False, str(exc),
                    "python -m super_agent.cli init --root <工作台目录>，"
                    "再设 SAFKC_WORKBENCH=<工作台目录>")
    cfg = Path(root) / "config" / "agent.json"
    if not cfg.is_file():
        return _row("workbench", False,
                    f"root={root} (source={source}) 缺 {cfg}",
                    f"python -m super_agent.cli init --root {root}")
    return _row("workbench", True, f"root={root} source={source} config={cfg}")


def check_rules() -> dict:
    """The rules root a session reads its charter from."""
    try:
        charter = package_resources.require_charter()
    except package_resources.InstallIncomplete as exc:
        return _row("rules", False, str(exc), "重装 wheel 以补齐 rules/charters")
    return _row("rules", True, f"charter={charter}")


def check_session_root() -> dict:
    """``agent.session_root`` resolved (relative values anchor at the root)."""
    try:
        resolved = session_root_mod.session_root()
    except session_root_mod.SessionRootMissing as exc:
        return _row("session-root", False, str(exc),
                    "在 <根>/config/agent.json 写 "
                    '"agent": {"session_root": "sessions"}（init 会写）')
    path = Path(resolved)
    if not path.is_dir():
        return _row("session-root", False,
                    f"session_root={path} 不存在",
                    f"mkdir -p {path}（init 会创建 <根>/sessions）")
    return _row("session-root", True, f"session_root={path}")


def check_runtime_root() -> dict:
    """Where the engine writes: index, cursor, outbox, ledger."""
    declared = agent_config.state_dir()
    if not declared:
        return _row("runtime-root", False, "未声明运行态根（paths.state_dir）",
                    '在 agent.json 写 "paths": {"state_dir": "data"}')
    path = Path(declared)
    if not path.is_dir():
        return _row("runtime-root", False, f"运行态根不存在：{path}",
                    f"mkdir -p {path}（init 会创建 <根>/data）")
    return _row("runtime-root", True, f"state_dir={path}")


def check_models() -> dict:
    """The model profile table and the catalog the dispatcher validates against."""
    from . import dispatch_catalog, model_profile_table, pick_worker_model

    problems: list[str] = []
    path = pick_worker_model._profiles_path()
    table = pick_worker_model.load_profiles(path)
    if not Path(path).is_file():
        problems.append(f"模型画像表不存在：{path}")
    elif not table:
        problems.append(f"模型画像表不可用：{path}")
    else:
        bad = model_profile_table.table_problem(table)
        if bad:
            problems.append(f"{path}：{bad}")
    catalog_path = (os.environ.get(dispatch_catalog.CONFIG_ENV) or "").strip()
    if not catalog_path:
        problems.append(f"未设 {dispatch_catalog.CONFIG_ENV}（模型目录来源未知）")
    else:
        try:
            dispatch_catalog.load(catalog_path)
        except dispatch_catalog.CatalogError as exc:
            problems.append(f"模型目录不可用：{exc}")
    if problems:
        return _row("models", False, "; ".join(problems),
                    "配 config/model_profiles.json 并设 KIMI_CODE_CONFIG_FILE")
    return _row("models", True, f"profiles={path} catalog={catalog_path}")


def check_credential(project: str | None = None) -> dict:
    """The GitHub credential's **source** and mask — never its value."""
    from .github import credential

    try:
        root, _source = agent_config.root()
    except workbench_root.WorkbenchRootMissing:
        root = agent_config.CHECKOUT
    if not project:
        # ``describe`` needs a project key; a global run has none. Answer the
        # global question the same way ``resolve`` does: is a value reachable?
        try:
            _value, source = credential.resolve(None)
        except credential.CredentialMissing as exc:
            return _row("credential", False, f"project=(global) {exc}",
                        "放一个项目级 token 文件，或设 GITHUB_TOKEN")
        return _row("credential", True,
                    f"project=(global) mask={credential.mask(_value)} "
                    f"source={source}")
    info = credential.describe(root, project)
    if info["problem"]:
        return _row("credential", False,
                    f"project={project or '(global)'} {info['problem']}",
                    "放一个项目级 token 文件，或设 GITHUB_TOKEN")
    if not info["configured"]:
        return _row("credential", False,
                    f"project={project or '(global)'} 未配置凭据（path={info['path']}）",
                    "写 <root>/auth/<project>.env，或设 GITHUB_TOKEN")
    return _row("credential", True,
                f"project={project or '(global)'} mask={info['mask']} "
                f"path={info['path']}")


def _allowlist_projects() -> dict:
    """The allowlist's project table, parsed without writing a cache."""
    from . import allowlist_validate

    path = agent_config.allowlist_file()
    if not path or not Path(path).is_file():
        return {}
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return dict(allowlist_validate.validate(doc).get("projects") or {})
    except (OSError, ValueError, allowlist_mod.AllowlistError):
        return {}


def check_project(project: str | None, cwd: str | None) -> dict:
    """The project is in the allowlist and its working directory is a repo."""
    table = _allowlist_projects()
    if not project:
        return _row("project", True,
                    f"未指定 --project（allowlist 项目：{', '.join(sorted(table)) or '(none)'}）")
    if project.lower() not in table:
        return _row("project", False,
                    f"{project} 不在项目表（{', '.join(sorted(table)) or '(none)'}）",
                    "在 allowlist 里登记该项目，或 --project 拼写核对")
    if not cwd:
        return _row("project", False, f"{project} 缺 --cwd",
                    "给 --cwd <项目 checkout 目录>")
    path = Path(cwd).expanduser()
    if not path.is_dir():
        return _row("project", False, f"--cwd 不存在：{path}",
                    f"核对项目目录：{path}")
    if not (path / ".git").exists():
        return _row("project", False, f"--cwd 不是 git 仓库：{path}",
                    "指向一个 git checkout（worker 需要提交）")
    repo = (table.get(project.lower()) or table.get(project) or {})
    repo_name = repo.get("repo") if isinstance(repo, dict) else ""
    return _row("project", True, f"{project} -> {path} ({repo_name or 'no repo'})")


def check_allowlist() -> dict:
    """The project table the engine loads, and how many projects it allows.

    Parsed here rather than through ``allowlist.load``: that class writes a
    ``.last-good`` cache on a good read, and a check must not create a file.
    """
    from . import allowlist_validate

    path = agent_config.allowlist_file()
    if not path:
        return _row("allowlist", False, "未配置 allowlist（github.allowlist_file 为空）",
                    "写 <根>/allowlist.json，或 --allowlist <文件>")
    if not Path(path).is_file():
        return _row("allowlist", False, f"allowlist 不存在：{path}",
                    "python -m super_agent.cli init --root <根> 会生成它")
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        table = allowlist_validate.validate(doc)
    except (OSError, ValueError) as exc:
        return _row("allowlist", False, f"allowlist 不可读：{path}：{exc}",
                    f"修复 {path}")
    except allowlist_mod.AllowlistError as exc:
        return _row("allowlist", False, f"allowlist 非法：{path}：{exc}",
                    f"修复 {path}")
    names = sorted(table.get("projects") or {})
    if not names:
        # A fresh ``init`` writes an empty table on purpose (nothing is allowed
        # until the operator names a project). "Not yet configured" is a real
        # state, not a broken one, so it passes with the next step spelled out.
        return _row("allowlist", True,
                    f"{path} 零项目（新根的正常状态）：先加项目再跑 run",
                    "在 allowlist.projects 里加至少一个项目")
    return _row("allowlist", True, f"{path} projects={', '.join(names)}")


def _safe(name: str, fn, *args, **kwargs) -> dict:
    try:
        return fn(*args, **kwargs)
    except agent_config.ConfigError as exc:
        return _row(name, False, str(exc),
                    f"修 config/agent.json：{name} 检查未运行")


def run_checks(*, project: str | None = None, cwd: str | None = None) -> dict:
    """Every check, in :data:`ORDER`; ``ok`` is the conjunction."""
    rows = [
        check_interpreter(),
        check_package(),
        check_workbench(),
        check_agent_config(),
        check_legacy_ui_keys(),
        _safe("rules", check_rules),
        _safe("session-root", check_session_root),
        _safe("runtime-root", check_runtime_root),
        _safe("models", check_models),
        check_credential(project),
        check_project(project, cwd),
        _safe("allowlist", check_allowlist),
    ]
    order = {name: index for index, name in enumerate(ORDER)}
    rows.sort(key=lambda row: order.get(row["name"], 99))
    return {"ok": all(row["ok"] for row in rows), "checks": rows}


__all__ = [
    "ORDER",
    "check_agent_config",
    "check_allowlist",
    "check_credential",
    "check_interpreter",
    "check_legacy_ui_keys",
    "check_models",
    "check_package",
    "check_project",
    "check_rules",
    "check_runtime_root",
    "check_session_root",
    "check_workbench",
    "run_checks",
]

