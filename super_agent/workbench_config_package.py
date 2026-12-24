"""Config package schema v3: export, budgets and member manifest (V4 §5.6/5.7).

The package is one JSON document. Its payload keeps the familiar ``files`` /
``rules`` / ``auth`` buckets (so older tooling reads them), and ``members`` is
the authoritative manifest: kind, source/target binding, sensitivity flag,
sha256 and byte length for every member. Normal packages never carry
``auth/{...}`` or ``workbench_ui.password_hash``; sensitive members require an
explicit ``include_sensitive=true`` import.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import workbench_config_bindings as bindings
from . import workbench_config_rules as rules_mod
from .workbench_result import result

PACKAGE_KIND = "config"
SCHEMA_VERSION = 3
FORMAT_REVISION = 1

#: Config-package budgets (shared by export and HTTP import).
PACKAGE_MAX_BYTES = 4 * 1024 * 1024
PACKAGE_MAX_MEMBER_BYTES = 512 * 1024
PACKAGE_MAX_MEMBERS = 500
HTTP_MAX_BODY = PACKAGE_MAX_BYTES + 64 * 1024

README_BODY = """# 配置包（schema v3）

本包由配置中心导出，只含配置项，不含运行态数据；用 `super_agent.workbench_config_cli`
预览与恢复。普通包不含 `auth/` 与 `workbench_ui.password_hash`（保留其他 UI 字段）；
敏感内容仅在显式 `include_sensitive=true`（CLI `--include-sensitive`）导出时出现，
此时包顶部带敏感横幅，只经可信通道传输并在用完后删除。

## 导出（在源工作台）

```bash
python -m super_agent.workbench_config_cli export --root <root> --out <package.json>
```

需要凭据或登录密码哈希时追加 `--include-sensitive`。

## 预览（不写文件）

```bash
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json>
```

预览零写入，输出成员 diff、`plan_hash` 与敏感掩码。根外成员（engine/allowlist/
overlay/gh_projects/model_profiles/roles/rules/auth）必须显式提供
`--remap <kind>=<目标路径>`（也接受 `--remap <旧路径>=<新路径>`），否则报
`unresolved_binding`。需要显式删除某个点路径时追加 `--deletions <点路径>`。

## 应用

把预览 stdout 给出的 `plan_hash` 带入 apply（缺少 `--confirm` 不会写入）：

```bash
python -m super_agent.workbench_config_cli apply --root <root> \\
  --package <package.json> --plan-hash <plan_hash> --confirm
```

包内容、字段、选项或目标文件 revision 任一变化都会报 `plan_hash_mismatch`，需重新
预览。确认旗标：敏感包需 `--include-sensitive`；旧版 v2 包需 `--allow-legacy-v2`
（普通 v2 仅可预览）；覆盖目标已有 `workbench_ui.password_hash` 需
`--confirm-sensitive-overwrite`；凭据指针变更需 `--confirm-credential-change`；
删除密码哈希需 `--deletions workbench_ui.password_hash --include-sensitive`。
多文件写入同一事务提交，失败整批回滚。

## 恢复后检查

```bash
python -m super_agent.cli inspect --root <root>
python -m super_agent.bootstrap check --root <root>
```

需要重启的项按预览/页面提示重启引擎后再核对页面 `/config` 与 `/health`。

## 不要与其他格式混用

完整机器迁移（含运行态数据）使用完整迁移包与 `python -m super_agent.migration`
（`export` / `restore` / `status`），备份使用 `python -m super_agent.cli backup`；
本配置包 JSON 不能交给 `migration restore`，备份包与完整迁移包也不是本格式。
"""

BANNER = (
    "⚠ 本包含明文凭据（auth/）与/或 workbench_ui.password_hash 等敏感配置。\n"
    "它等同于这台机器上相应部分的身份；只经可信通道传输，用完后删除。\n"
)

SENSITIVE_KINDS = ("auth", "workbench_ui")


def canonical_bytes(doc) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package_hash(package: dict) -> str:
    """Stable hash of the package content (independent of file formatting)."""
    raw = json.dumps(package, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return digest(raw)


def _code_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True, timeout=5, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def export_package(root, doc: dict | None = None, *, include_sensitive: bool = False,
                   engine=None, env=None) -> dict:
    """Build a schema-v3 config package; refuses packages over budget."""
    from .workbench_config_package_collect import (
        collect_auth, collect_docs, collect_rules,
    )

    base = Path(root)
    document = doc or {}
    members, warnings, findings = collect_docs(
        base, document, include_sensitive=bool(include_sensitive), engine=engine,
        env=env)
    rule_members, rules_section, rule_warnings, rule_findings = collect_rules(
        base, document)
    members.extend(rule_members)
    warnings.extend(rule_warnings)
    findings.extend(rule_findings)
    if rule_warnings and any("拒绝生成配置包" in line for line in rule_warnings):
        return result("config_export", ok=False, code="package_budget_exceeded",
                      errors=list(w for w in rule_warnings if "拒绝生成配置包" in w)
                      + ["请改用磁盘完整迁移包：python -m super_agent.migration ..."])
    auth_members, auth_payload, auth_warnings = [], {}, []
    if include_sensitive:
        auth_members, auth_payload, auth_warnings = collect_auth(base)
        members.extend(auth_members)
    else:
        if (base / "auth").is_dir() and any((base / "auth").iterdir()):
            warnings.append("普通包不含 auth/：凭据未导出（需要时显式 include_sensitive）")
    warnings.extend(auth_warnings)

    files = {}
    for item in members:
        if item["kind"] in ("rule", "auth"):
            continue
        files[item["payload_key"]] = item["payload"]
    manifest = []
    for item in members:
        row = {key: value for key, value in item.items() if key != "payload"}
        manifest.append(row)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "format_revision": FORMAT_REVISION,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "code_commit": _code_commit(),
        "include_sensitive": bool(include_sensitive),
        "deletions": [],
        "members": manifest,
        "files": files,
        "readme": (BANNER + "\n" if include_sensitive else "") + README_BODY,
    }
    if rules_section:
        payload["rules"] = rules_section
    if auth_payload:
        payload["auth"] = auth_payload

    errors = _budget_problems(payload, members)
    if errors:
        return result("config_export", ok=False, code="package_budget_exceeded",
                      errors=errors + ["请改用磁盘完整迁移包："
                                       "python -m super_agent.migration ..."])
    raw = canonical_bytes(payload)
    from . import workbench_engine_config as engine_mod

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "package_hash": package_hash(payload),
        "files": files,
        "bytes": len(raw),
        "count": len(files),
        "members": len(manifest),
        "rules": sorted(rules_section),
        "layers": sorted(rules_section),
        "rule_files": sum(len(v) for v in rules_section.values()),
        "auth_files": len(auth_payload),
        "findings": findings,
        "include_sensitive": bool(include_sensitive),
        "contains_credentials": bool(auth_payload),
        "dropped": ["github.token_file", "github.token_env"],
        "budgets": {"package_bytes": PACKAGE_MAX_BYTES,
                    "member_bytes": PACKAGE_MAX_MEMBER_BYTES,
                    "members": PACKAGE_MAX_MEMBERS},
        **engine_mod.export_evidence(base),
    }
    return result("config_export", evidence=evidence, warnings=warnings) | {
        "text": raw.decode("utf-8"), "package": payload}


def _budget_problems(payload: dict, members: list[dict]) -> list[str]:
    errors: list[str] = []
    raw = canonical_bytes(payload)
    if len(raw) > PACKAGE_MAX_BYTES:
        errors.append(f"配置包 {len(raw)} 字节，超过总预算 {PACKAGE_MAX_BYTES}")
    if len(members) > PACKAGE_MAX_MEMBERS:
        errors.append(f"成员 {len(members)} 个，超过上限 {PACKAGE_MAX_MEMBERS}")
    for item in members:
        if int(item.get("bytes") or 0) > PACKAGE_MAX_MEMBER_BYTES:
            errors.append(f"{item['kind']} {item['payload_key']} 有 {item['bytes']} "
                          f"字节，超过单成员上限 {PACKAGE_MAX_MEMBER_BYTES}")
    return errors


__all__ = ["BANNER", "FORMAT_REVISION", "PACKAGE_KIND", "PACKAGE_MAX_BYTES",
           "PACKAGE_MAX_MEMBERS", "PACKAGE_MAX_MEMBER_BYTES", "README_BODY",
           "SCHEMA_VERSION", "canonical_bytes", "digest", "export_package",
           "package_hash"]
