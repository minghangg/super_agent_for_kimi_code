"""``engine_update``: write validated runtime settings into the real engine file."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import workbench_config_capabilities as caps
from . import workbench_engine_config as engine_mod
from .workbench_config_plan import NEEDS_RESTART, plan

CONTROL_KEYS = frozenset({"confirm", "_phase", "job_id", "plan_hash", "csrf",
                          "confirm_credential_change", "confirm_sensitive_overwrite",
                          "allow_legacy_v2"})


def _set_dotted(doc: dict, dotted: str, value) -> None:
    node = doc
    parts = dotted.split(".")
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _field_map() -> dict:
    out = {}
    for item in caps.fields("engine_update"):
        name = item["name"]
        out[name] = item
        out[name.replace(".", "_")] = item
    return out


def engine_update(root, doc: dict, body: dict) -> dict:
    """Change whitelisted engine runtime fields (ports, host, enabled, source…)."""
    from . import config as config_mod
    from . import listener_config

    ctx = engine_mod.current() or engine_mod.resolve(root)
    label = ctx.get("label") or engine_mod.DEFAULT_LABEL
    raw_path = str(ctx.get("abs_path") or "")
    if not raw_path or ctx.get("problem"):
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="engine_target_unusable",
                    errors=[f"无法确定实际 engine 配置文件：{ctx.get('problem') or '缺少来源'}"])
    path = Path(raw_path)
    if path.exists() and not path.is_file():
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="engine_target_unusable", errors=["engine 配置路径不是文件"])
    if not path.parent.is_dir() or not os.access(path.parent, os.W_OK):
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="engine_target_unusable", errors=["engine 配置父目录不存在或不可写"])
    raw_doc, read_problem = engine_mod.read_document(path)
    if read_problem:
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="engine_unreadable", errors=[read_problem])
    allowed = _field_map()
    candidate = copy.deepcopy(raw_doc)
    changed = {}
    for key, value in (body or {}).items():
        if str(key).startswith("_") or key in CONTROL_KEYS:
            continue
        item = allowed.get(str(key))
        if item is None:
            return plan(target=label, document=doc, restart=NEEDS_RESTART,
                        code="field_not_allowed",
                        errors=[f"engine_update 不接受字段 {key!r}；可用："
                                + "、".join(f["name"] for f in caps.fields("engine_update"))])
        if value in (None, ""):
            continue
        _set_dotted(candidate, item["name"], value)
        changed[item["name"]] = value
    if not changed:
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="no_change", errors=["没有可改的运行配置字段"])
    effective = engine_mod.effective(candidate)
    try:
        config_mod.validate(config_mod._deep_merge(config_mod.DEFAULTS, candidate))
    except config_mod.ConfigError as exc:
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="engine_config_invalid",
                    errors=[f"写入后 engine 配置未通过校验：{exc}"])
    bound = _bound_ports(root, doc)
    rows = listener_config.rows(candidate, bound_ports=bound)
    warnings = listener_config.warnings(candidate, bound_ports=bound)
    blocking, seen = [], set()
    for row in rows:
        section = str(row.get("key") or "").split(".", 1)[0]
        touched = any(str(key).split(".", 1)[0] == section for key in changed)
        for item in row.get("conflicts") or []:
            message = str(item.get("message") or "")
            if message in seen:
                continue
            seen.add(message)
            if item.get("kind") == "config_duplicate" or touched:
                blocking.append(item)
    if blocking:
        return plan(target=label, document=doc, restart=NEEDS_RESTART,
                    code="port_conflict",
                    errors=[c["message"] for c in blocking],
                    extra={"conflicts": blocking, "ports": rows,
                           "fields": changed})
    warnings.append("运行配置/端口改动需重启引擎生效；当前进程仍用旧监听参数")
    return plan(target=label, document=candidate, restart=NEEDS_RESTART,
                warnings=warnings,
                extra={"fields": changed, "conflicts": [], "ports": rows,
                       "engine_source": ctx.get("source") or "",
                       "effective": effective})


def _bound_ports(root, doc) -> dict:
    from . import workbench_ui_config_view as config_view

    return config_view._bound_ports(root, doc)


__all__ = ["CONTROL_KEYS", "engine_update"]
