"""N-05: engine ``workbench_ui`` session/lock keys are legacy dead keys.

Current compatibility window: the engine config still accepts
``workbench_ui.session_days`` / ``max_failures`` / ``lockout_minutes`` and every
read still comes from ``config/workbench_ui.json``. Doctor, bootstrap and the
page warn per key (``legacy_ui_engine_key``) and point at the UI file. The
migration tool writes the three values into the UI document and removes them
from the engine document in one multi-file transaction; a differing UI value is
shown as a conflict and never silently overwritten.

A future release flips :data:`STRICT_LEGACY_UI` (verified by tests only here):
residual keys then fail validation with the dedicated ``legacy_ui_keys`` error
and the migration command. This release must not refuse to start an unmigrated
deployment.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import workbench_engine_config as engine_mod
from .workbench_config_plan import IMMEDIATE, plan
#: Keys that moved to ``config/workbench_ui.json``.
UI_KEYS = ("session_days", "max_failures", "lockout_minutes")

#: Target document named in every warning.
TARGET = "config/workbench_ui.json"

#: Next-release strict switch: tests flip this; this release keeps it False.
STRICT_LEGACY_UI = False

#: Warning code every check carries.
WARNING_CODE = "legacy_ui_engine_key"


def legacy_keys(doc: dict | None) -> dict:
    """``{key: value}`` for the three legacy keys declared in an engine doc."""
    section = (doc or {}).get("workbench_ui") if isinstance(doc, dict) else None
    if not isinstance(section, dict):
        return {}
    return {key: section[key] for key in UI_KEYS if key in section}


def migrate_command(root=None) -> str:
    base = f' --root "{root}"' if root else " --root <root>"
    return f"python -m super_agent.workbench_ui_legacy apply{base} --confirm"


def warnings_for_doc(doc: dict | None, root=None) -> list[str]:
    """Per-key ``legacy_ui_engine_key`` WARN lines naming the UI target."""
    out = []
    for key in legacy_keys(doc):
        out.append(
            f"{WARNING_CODE}: workbench_ui.{key} 写在 engine 配置但**不生效**："
            f"实际值只从 {TARGET} 读取；请迁移：{migrate_command(root)}")
    return out


def strict_problem(cfg: dict | None) -> str:
    """Next-release refusal for residual legacy keys (``""`` otherwise).

    The strict path is active when :data:`STRICT_LEGACY_UI` is true **or** the
    keys have already been removed from the engine ``ALLOWED_KEYS`` registry —
    the next release does both, and a test may simulate either half.
    """
    from . import config_defaults

    present = legacy_keys(cfg)
    if not present:
        return ""
    allowed = config_defaults.ALLOWED_KEYS.get("workbench_ui") or frozenset()
    strict_keys = any(key not in allowed for key in present)
    if not STRICT_LEGACY_UI and not strict_keys:
        return ""
    names = ", ".join(f"workbench_ui.{key}" for key in present)
    return (f"legacy_ui_keys: engine 配置仍含已迁移到 {TARGET} 的旧键 ({names})；"
            f"当前版本拒绝启动。先迁移：{migrate_command()}")


def page_section(root, engine_doc: dict | None) -> dict:
    """The page's view of legacy keys: ineffective rows + effective UI values."""
    from . import workbench_ui_auth

    current = workbench_ui_auth.settings(root)
    rows = []
    for key, value in legacy_keys(engine_doc).items():
        rows.append({
            "key": f"workbench_ui.{key}", "engine_value": value,
            "effective_value": current.get(key),
            "target": TARGET, "effective": False,
            "note": "不生效：实际值只看 " + TARGET,
        })
    return {
        "rows": rows,
        "target": TARGET,
        "effective": {key: current.get(key) for key in UI_KEYS},
        "effective_ok": bool(current.get("ok")),
        "warnings": warnings_for_doc(engine_doc, root),
        "command": migrate_command(root),
    }


def render(section: dict) -> str:
    """HTML for the page's legacy UI key block."""
    import html

    rows = section.get("rows") or []
    body = ["<h2>历史 UI 键（N-05）</h2>"]
    if not rows:
        body.append('<p class="hint">engine 配置中没有 workbench_ui 历史死键；'
                    f'实际值来自 {html.escape(str(section.get("target") or TARGET))}。</p>')
        return "".join(body)
    lines = []
    for row in rows:
        lines.append(
            f"<tr><td>{html.escape(str(row['key']))}</td>"
            f"<td>{html.escape(str(row['engine_value']))}</td>"
            f"<td>不生效</td>"
            f"<td>{html.escape(str(row['target']))}（当前生效值 "
            f"{html.escape(str(row['effective_value']))}）</td></tr>")
    body.append('<table><caption>engine 中的旧 UI 键：不生效</caption>'
                "<tr><th>键</th><th>engine 值</th><th>状态</th><th>目标</th></tr>"
                + "".join(lines) + "</table>")
    body.append(f'<p class="hint">迁移命令：<code>{html.escape(section.get("command") or "")}'
                "</code></p>")
    return "".join(body)


def _validate_ui(candidate: dict) -> str:
    from . import workbench_ui_auth

    if not isinstance(candidate, dict):
        return "UI 文档顶层应是对象"
    version = candidate.get("schema_version")
    if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
        return "UI 文档 schema_version 应为整数"
    section = candidate.get("workbench_ui")
    if section is not None and not isinstance(section, dict):
        return "UI 文档 workbench_ui 应为对象"
    section = section or {}
    ranges = {"session_days": (workbench_ui_auth.SESSION_DAYS_RANGE, int),
              "max_failures": (workbench_ui_auth.MAX_FAILURES_RANGE, int),
              "lockout_minutes": (workbench_ui_auth.LOCKOUT_MINUTES_RANGE, float)}
    for key, (limits, kind) in ranges.items():
        if key not in section:
            continue
        value = section[key]
        if isinstance(value, bool):
            return f"workbench_ui.{key} 不是数字：{value!r}"
        try:
            number = kind(value)
        except (TypeError, ValueError):
            return f"workbench_ui.{key} 不是数字：{value!r}"
        if not limits[0] <= number <= limits[1]:
            return f"workbench_ui.{key} 越界（{limits[0]}-{limits[1]}）：{value}"
    return ""


def migrate_plan(root, doc: dict, body: dict) -> dict:
    """Plan the two-file migration: write UI values, remove engine keys."""
    from . import workbench_config_diff as diff
    from . import workbench_config_write as writer
    from . import workbench_ui_auth

    ctx = engine_mod.current() or engine_mod.resolve(root)
    engine_path = str(ctx.get("abs_path") or "")
    engine_doc, problem = engine_mod.read_document(engine_path) if engine_path \
        else ({}, "engine 配置来源未知")
    if problem:
        return plan(target=TARGET, document=doc, restart=IMMEDIATE,
                    code="engine_unreadable", errors=[problem])
    legacy = legacy_keys(engine_doc)
    if not legacy:
        return plan(target=TARGET, document=doc, restart=IMMEDIATE,
                    code="no_legacy_ui_keys",
                    errors=["engine 配置中没有 workbench_ui 历史死键，无需迁移"])
    ui_path = workbench_ui_auth.path(root)
    current_ui, ui_problem = workbench_ui_auth.document(root)
    if ui_problem:
        return plan(target=TARGET, document=doc, restart=IMMEDIATE,
                    code="ui_unreadable",
                    errors=[f"{ui_problem}；请修好 {TARGET}；{cli_hint(root)}"])
    ui_new = copy.deepcopy(current_ui) or {"schema_version": 1}
    section = ui_new.get("workbench_ui")
    if not isinstance(section, dict):
        section = {}
        ui_new["workbench_ui"] = section
    conflicts = []
    for key, value in legacy.items():
        if key in section and section[key] != value:
            conflicts.append({"key": key, "engine": value, "ui": section[key],
                              "target": TARGET})
        section[key] = value
    if conflicts and not body.get("overwrite_ui"):
        proposed_rows = diff.between(current_ui, ui_new)
        return plan(target=TARGET, document=current_ui, restart=IMMEDIATE,
                    code="legacy_ui_conflict",
                    errors=[f"UI 文件 {TARGET} 已有不同的值：冲突键 "
                            + ", ".join(c["key"] for c in conflicts)
                            + "；请核对 diff 后显式传 overwrite_ui=true 覆盖"],
                    extra={"conflicts": conflicts, "rows": proposed_rows,
                           "summary": diff.describe(proposed_rows),
                           "proposed_diff": proposed_rows})
    ui_problem = _validate_ui(ui_new)
    if ui_problem:
        return plan(target=TARGET, document=current_ui, restart=IMMEDIATE,
                    code="ui_invalid", errors=[ui_problem])
    engine_new = copy.deepcopy(engine_doc)
    engine_section = engine_new.get("workbench_ui")
    if isinstance(engine_section, dict):
        for key in legacy:
            engine_section.pop(key, None)
        if not engine_section:
            engine_new.pop("workbench_ui", None)
    extra_files = [{
        "rel": ctx.get("label") or engine_mod.DEFAULT_LABEL,
        "path": engine_path,
        "text": writer.dumps(engine_new).decode("utf-8"),
    }]
    warnings = [f"把 {len(legacy)} 个旧 UI 键写入 {TARGET}，并从 engine 配置移除"
                f"（{ctx.get('label') or 'engine'}）；两文件同一事务，失败全部回滚"]
    return plan(target=TARGET, document=ui_new, restart=IMMEDIATE,
                warnings=warnings,
                extra={"legacy_keys": list(legacy), "source_engine": ctx.get("label"),
                       "migrated_keys": sorted(legacy),
                       "engine_diff": diff.between(engine_doc, engine_new),
                       "extra_files": extra_files})


def cli_hint(root=None) -> str:
    return "CLI 修复：" + migrate_command(root)


def main(argv=None) -> int:
    import argparse

    from . import workbench_config_service as service
    from . import workbench_ui_config as ui_config

    ap = argparse.ArgumentParser(prog="super_agent.workbench_ui_legacy",
                                 description="N-05 UI legacy key migration")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("preview", "apply"):
        row = sub.add_parser(name)
        row.add_argument("--root", required=True)
        row.add_argument("--engine", default=None)
        row.add_argument("--overwrite-ui", action="store_true")
        row.add_argument("--confirm", action="store_true")
        row.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    explicit = args.engine
    if explicit and not Path(explicit).is_absolute() and \
            str(explicit) not in (engine_mod.DEFAULT_LABEL,
                                  engine_mod.EXTERNAL_LABEL):
        explicit = str(root / explicit)
    ctx = engine_mod.resolve(root, explicit=explicit)
    doc, _problem = ui_config.document(root / "config" / "agent.json")
    body = {"overwrite_ui": bool(args.overwrite_ui)}
    if args.command == "preview":
        out = service.preview(root, doc, "legacy_ui_keys_migrate", body,
                              engine=ctx)
    else:
        if args.confirm:
            body["confirm"] = True
        out = service.apply(root, doc, "legacy_ui_keys_migrate", body,
                            engine=ctx)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"{args.command}: {'ok' if out.get('ok') else out.get('code')}")
        for line in out.get("errors") or []:
            print(f"  error: {line}")
        for line in out.get("warnings") or []:
            print(f"  warn: {line}")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["STRICT_LEGACY_UI", "TARGET", "UI_KEYS", "WARNING_CODE", "cli_hint",
           "legacy_keys", "main", "migrate_command", "migrate_plan",
           "page_section", "render", "strict_problem", "warnings_for_doc"]
