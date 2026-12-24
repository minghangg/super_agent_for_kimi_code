"""The configuration capability registry: operations, fields and read-only items.

One table drives the page forms, the API field contract and the capability rows
(source / effective value / restart class / pending restart). UI code reads the
labels and field types here instead of keeping a second ``OPERATION_LABELS``.
"""
from __future__ import annotations

def _f(name: str, label: str, typ: str = "str", **extra) -> dict:
    row = {"name": name, "label": label, "type": typ}
    row.update(extra)
    return row


_RESTART_WORDS = {"immediate": "立即生效", "restart": "改后需重启引擎",
                  "next_dispatch": "下次派单起生效"}

_ENGINE_FIELDS = [
    _f("bus.host", "总线监听地址", "str"),
    _f("bus.port", "总线端口（1-65535）", "int"),
    _f("bus.timeout_s", "总线超时秒", "float"),
    _f("engine.at_question_port", "AT 问答端口（1-65535）", "int"),
    _f("engine.at_service", "AT 服务开关", "onoff"),
    _f("engine.at_question_page", "问答链接模式", "str"),
    _f("engine.cooldown_s", "冷却秒", "float"),
    _f("github.source", "Issue 来源", "choice", choices=["none", "fixture", "live"]),
    _f("github.repo", "单仓 owner/repo", "str"),
    _f("github.fixture", "fixture 路径", "str"),
    _f("github.poll_interval_s", "轮询间隔秒", "float"),
    _f("github.max_issues", "每轮最多活单", "int"),
    _f("github.max_comments_per_issue", "单轮评论预算", "int"),
    _f("github.max_concurrent", "抓取并发", "int"),
    _f("github.etag_cache", "启用 ETag 缓存", "bool"),
    _f("github.local_cache_ttl_s", "缓存 TTL 秒", "float"),
    _f("readapi.enabled", "只读 API 开关", "onoff"),
    _f("readapi.host", "只读 API 主机", "str"),
    _f("readapi.port", "只读 API 端口（1-65535）", "int"),
    _f("workbench_ui.enabled", "页面开关", "onoff"),
    _f("workbench_ui.host", "页面主机", "str"),
    _f("workbench_ui.port", "页面端口（1-65535）", "int"),
]

_PROJECT_FIELDS = [
    _f("cwd", "项目工作目录", "str"),
    _f("mode", "mode", "choice", choices=["observe", "assist"]),
    _f("creation_mode", "creation_mode", "choice", choices=["pm_created"]),
    _f("issues", "issues（逗号分隔整数）", "list_int"),
    _f("actions", "actions（逗号分隔）", "list_str"),
    _f("roles", "roles（逗号分隔）", "list_str"),
    _f("at_mode", "AT 模式", "bool"),
    _f("rules_root", "rules_root（路径或 JSON）", "json_or_str"),
    _f("agent_runtime", "agent_runtime", "str"),
    _f("source", "source（provider 或 JSON）", "json_or_str"),
    _f("credential", "credential 指针（非密钥正文）", "str"),
    _f("model_profile", "model_profile", "str"),
    _f("confirm_credential_change", "确认凭据指针变更", "bool"),
]

FIELDS = {
    "project_add": [_f("name", "项目短名", required=True),
                    _f("repo", "owner/repo", required=True), *_PROJECT_FIELDS],
    "project_update": [_f("name", "项目短名", required=True),
                       *_PROJECT_FIELDS],
    "project_remove": [_f("name", "项目短名", required=True)],
    "role_update": [_f("role", "角色名", required=True),
                    _f("aliases", "别名（逗号分隔）", "list_str"),
                    _f("prefix", "评论前缀"), _f("delivery_prefix", "交付前缀")],
    "display_tz_update": [_f("display_tz", "时区名", required=True)],
    "engine_update": _ENGINE_FIELDS,
    "gh_projects_update": [_f("project", "项目短名", required=True),
                           _f("repo", "owner/repo（留空并勾选移除）"),
                           _f("remove", "移除该项目登记", "bool")],
    "model_update": [_f("role", "角色名", required=True),
                     _f("project", "项目短名（留空＝全局）"),
                     _f("model", "模型"), _f("effort", "effort")],
    "model_project_clear": [_f("project", "项目短名", required=True),
                            _f("role", "角色名", required=True)],
    "model_rotation_update": [
        _f("rotation", "轮换档位（每行 model,effort）", "textarea"),
        _f("project", "项目短名（不支持，提交会被拒绝）")],
    "ctx_gate_update": [
        _f("oneshot_refuse", "oneshot_refuse（0-1）", "float"),
        _f("refuse", "refuse（0-1）", "float"),
        _f("pm_warn", "pm_warn（0-1）", "float"),
        _f("pm_refuse", "pm_refuse（0-1）", "float"),
        _f("handoff", "handoff（0-1）", "float"),
        _f("force_hard", "force_hard（0-1）", "float")],
    "trash_root_update": [_f("trash_root", "回收站地址")],
    "charter_repo_root_update": [_f("repo_root", "工作仓层根（绝对路径）")],
    "charter_project_root_update": [_f("project_root", "项目层根（绝对路径）")],
    "legacy_ui_keys_migrate": [_f("overwrite_ui", "冲突时显式覆盖", "bool")],
    "config_import": [
        _f("package", "配置包 JSON（files/auth/rules/members）", "textarea"),
        _f("files", "files 对象 JSON（v2/简式）", "textarea"),
        _f("auth", "auth 对象 JSON（敏感）", "textarea"),
        _f("rules", "rules 对象 JSON（可选）", "textarea"),
        _f("package_path", "或选择允许目录内的包"), _f("upload_id", "或上传暂存 id"),
        _f("include_sensitive", "包含敏感内容", "bool"),
        _f("allow_legacy_v2", "允许旧版 v2 包", "bool"),
        _f("confirm_sensitive_overwrite", "确认覆盖密码哈希", "bool"),
        _f("confirm_credential_change", "确认凭据指针变更", "bool"),
        _f("remap", "remap（KIND=PATH，逗号分隔）", "list_str"),
        _f("deletions", "显式删除点路径（逗号分隔）", "list_str")],
    "ledger_import": [
        _f("text", "台账 JSONL 正文", "textarea"),
        _f("repo", "项目 owner/repo"), _f("package_path", "或允许目录内文件"),
        _f("upload_id", "或上传暂存 id")],
    "rules_import": [
        _f("rules", "rules 对象 JSON", "textarea"),
        _f("package_path", "或允许目录内文件"), _f("upload_id", "或上传暂存 id")],
    "project_credential_set": [
        _f("project", "项目短名", required=True),
        _f("token", "项目 GitHub token（只写不读回）", "password", required=True)],
    "project_credential_clear": [_f("project", "项目短名", required=True)],
    "config_export": [
        _f("include_sensitive", "包含敏感内容（需 confirm）", "bool"),
        _f("confirm", "确认敏感下载", "bool")],
    "ledger_export": [_f("repo", "项目 owner/repo"), _f("since", "起始时间"),
                      _f("until", "结束时间")],
    "password_set": [_f("password", "新密码", "password", required=True)],
}

OPERATIONS = {
    "project_add": {"title": "新增项目", "tag": "D2", "kind": "form"},
    "project_update": {"title": "改项目配置", "tag": "D3", "kind": "form"},
    "project_remove": {"title": "移除项目", "tag": "D4", "kind": "form"},
    "role_update": {"title": "改角色前缀／别名", "tag": "R1", "kind": "form"},
    "display_tz_update": {"title": "改显示时区", "tag": "T1", "kind": "form"},
    "engine_update": {"title": "改运行配置与端口", "tag": "P1", "kind": "form"},
    "gh_projects_update": {"title": "维护 gh_projects 登记", "tag": "D5",
                           "kind": "form"},
    "model_update": {"title": "改角色模型", "tag": "M3", "kind": "form"},
    "model_project_clear": {"title": "清除项目模型覆盖", "tag": "M5",
                            "kind": "form"},
    "model_rotation_update": {"title": "改轮换档位", "tag": "M6", "kind": "form"},
    "ctx_gate_update": {"title": "改 ctx_gate 阈值", "tag": "T2", "kind": "form"},
    "trash_root_update": {"title": "改回收站地址", "tag": "P3", "kind": "form"},
    "charter_repo_root_update": {"title": "改工作仓层根", "tag": "L1",
                                 "kind": "form"},
    "charter_project_root_update": {"title": "改项目层根", "tag": "L2",
                                    "kind": "form"},
    "legacy_ui_keys_migrate": {"title": "迁移 engine 历史 UI 键", "tag": "N-05",
                               "kind": "form"},
    "config_import": {"title": "导入配置包", "tag": "C2", "kind": "import"},
    "ledger_import": {"title": "导入台账", "tag": "G2", "kind": "import"},
    "rules_import": {"title": "导入规则层", "tag": "C3", "kind": "import"},
    "config_export": {"title": "导出配置包", "tag": "C1", "kind": "export"},
    "ledger_export": {"title": "导出台账", "tag": "G1", "kind": "export"},
    "project_credential_set": {"title": "设置项目凭据", "tag": "A4",
                               "kind": "credential"},
    "project_credential_clear": {"title": "清除项目凭据", "tag": "A5",
                                 "kind": "credential"},
    "password_set": {"title": "设置登录密码", "tag": "A6", "kind": "guarded"},
}

#: Items covered without a write, and why (code / inventory only).
READ_ONLY = (
    {"item": "角色动作策略", "source": "issue_cli._policy（代码）",
     "note": "动作集合硬编码于代码，不开放为网页写项；角色别名/前缀可写"},
    {"item": "auth 目录清点", "source": "auth/", "note": "只读：名称与字节数，不显示内容"},
    {"item": "章程文件", "source": "rules/charters/", "note": "只读：改章程走提案流程"},
    {"item": "完整迁移", "source": "migration CLI/worker · /migration",
     "note": "完整迁移包、跨机/同机任务与 worker 状态见 /migration 与 "
             "python -m super_agent.migration；配置包请用 config_export/import"},
)


def spec(operation: str) -> dict | None:
    return OPERATIONS.get(str(operation or ""))


def fields(operation: str) -> list[dict]:
    return list(FIELDS.get(str(operation or ""), []))


def operations(kind: str | None = None) -> dict:
    return {name: dict(meta) for name, meta in OPERATIONS.items()
            if kind is None or meta.get("kind") == kind}


def labels(kind: str | None = None) -> dict:
    """``operation -> (title, tag, {field: label})`` for page compatibility."""
    out = {}
    for name, meta in operations(kind).items():
        out[name] = (meta["title"], meta["tag"],
                     {f["name"]: f["label"] for f in fields(name)})
    return out


def _port_summary(engine_doc: dict) -> str:
    from . import listener_config

    rows = listener_config.rows(engine_doc or {}, probe=lambda _port: False)
    return "、".join(f"{row['name']}={row['value']}" for row in rows)


def capability_rows(root, doc: dict, engine_doc: dict, *,
                    restart_map: dict | None = None,
                    pending_restart=None, engine_label: str = "engine") -> list[dict]:
    """Every capability with its source, effective value and restart status."""
    restart_map = restart_map or {}
    rows = []
    effective = {
        "project_add": f"{len((doc or {}).get('github', {}).get('projects') or {})} 个内联项目 / allowlist",
        "project_update": "见项目表（allowlist）",
        "project_remove": "见项目表（allowlist）",
        "role_update": "见角色权限矩阵",
        "display_tz_update": str((engine_doc or {}).get("display_tz") or "默认 Asia/Shanghai"),
        "engine_update": _port_summary(engine_doc or {}),
        "gh_projects_update": "见 gh_projects 登记",
        "model_update": "全局／项目×角色画像（模型矩阵见上）",
        "model_project_clear": "项目×角色覆盖（模型矩阵见上）",
        "model_rotation_update": "画像表 rotation 数组",
        "ctx_gate_update": "ctx_gate.thresholds（6 项）",
        "trash_root_update": "见路径段回收站",
        "charter_repo_root_update": "charter.repo_root",
        "charter_project_root_update": "charter.project_root",
        "legacy_ui_keys_migrate": "engine 历史 UI 键迁移",
        "config_import": "配置包 schema v3",
        "ledger_import": "data/ledger.jsonl",
        "rules_import": "repo / project 两层规则",
        "config_export": "schema v3 配置包下载",
        "ledger_export": "ledger.jsonl 下载",
        "project_credential_set": "auth/projects/<项目>.env（掩码）",
        "project_credential_clear": "auth/projects/<项目>.env",
        "password_set": "config/workbench_ui.json（独立流程）",
    }
    for name, meta in OPERATIONS.items():
        rows.append({
            "item": meta["title"], "operation": name, "tag": meta["tag"],
            "kind": meta["kind"], "source": engine_label if name in
            ("display_tz_update", "engine_update") else effective.get(name, ""),
            "effective": effective.get(name, ""),
            "restart": restart_map.get(name, ""),
            "restart_word": _RESTART_WORDS.get(restart_map.get(name, ""), ""),
            "pending_restart": pending_restart,
            "status": "guarded" if meta["kind"] in ("credential", "guarded")
            else "writable",
        })
    for row in READ_ONLY:
        rows.append({**row, "operation": "", "tag": "只读",
                     "kind": "read_only", "effective": row.get("source", ""),
                     "restart": "", "restart_word": "", "pending_restart": None,
                     "status": "code_readonly"})
    return rows


__all__ = ["FIELDS", "OPERATIONS", "READ_ONLY", "capability_rows", "fields",
           "labels", "operations", "spec"]
