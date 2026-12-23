"""``display_tz_update``: write the actual engine config, not agent.json (display contract).

Preview shows the old engine value, the new value and the agent dead key that is
removed in the same transaction. Apply re-reads the file afterwards, computes the
effective value through ``agent_config.overrides()`` + ``config.load()``, and
reports ``restart_required`` from :mod:`super_agent.workbench_ui_restart`.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import workbench_engine_config as engine_mod
from .workbench_config_plan import NEEDS_RESTART, plan

#: Body keys a browser must never use to redirect an engine write.
_FORBIDDEN_FIELDS = ("engine_path", "path", "config_path", "target")


def _hint(root, ctx: dict, zone: str = "UTC") -> str:
    target = ctx.get("label") or engine_mod.DEFAULT_LABEL
    if target == engine_mod.DEFAULT_LABEL:
        engine_arg = ""
    elif target == engine_mod.EXTERNAL_LABEL:
        engine_arg = ' --engine "<实际 engine 配置文件路径>"'
    else:
        engine_arg = f" --engine {target}"
    return (f"CLI 修复：python -m super_agent.workbench_config_display --root "
            f"\"{root}\"{engine_arg} --set display_tz={zone} --confirm")


def public_hint(root, ctx: dict, zone: str = "UTC") -> str:
    return _hint(root, ctx, zone)


def _target_problem(root, ctx: dict) -> str:
    path = Path(str(ctx.get("abs_path") or ""))
    if not str(ctx.get("abs_path") or "") or ctx.get("problem"):
        return (f"无法确定实际 engine 配置文件：{ctx.get('problem') or '缺少来源'}；"
                + _hint(root, ctx))
    label = ctx.get("label") or engine_mod.DEFAULT_LABEL
    if path.exists() and not path.is_file():
        return (f"engine 配置路径不是文件（{label}）；" + _hint(root, ctx))
    if not path.parent.is_dir():
        return (f"engine 配置文件（{label}）的父目录不存在；" + _hint(root, ctx))
    if not os.access(path.parent, os.W_OK):
        return (f"engine 配置文件（{label}）的父目录不可写；" + _hint(root, ctx))
    return ""


def display_tz_update(root, doc: dict, body: dict) -> dict:
    """T1: set ``display_tz`` in the actual engine config; remove agent dead key."""
    from . import config as config_mod
    from . import timefmt
    from . import workbench_config_write as writer

    picked = [name for name in _FORBIDDEN_FIELDS if name in body]
    if picked:
        return plan(target=engine_mod.DEFAULT_LABEL, document=doc,
                    restart=NEEDS_RESTART, code="path_not_allowed",
                    errors=["浏览器不能提交 engine 文件路径：目标只由启动参数/检查确定"])
    zone = str(body.get("display_tz") or "").strip()
    try:
        timefmt.zone(zone)
    except timefmt.TimefmtError as exc:
        return plan(target=engine_mod.DEFAULT_LABEL, document=doc,
                    restart=NEEDS_RESTART, code="bad_zone", errors=[str(exc)])
    ctx = engine_mod.current() or engine_mod.resolve(root)
    target_label = ctx.get("label") or engine_mod.DEFAULT_LABEL
    problem = _target_problem(root, ctx)
    if problem:
        return plan(target=target_label, document=doc, restart=NEEDS_RESTART,
                    code="engine_target_unusable", errors=[problem])
    engine_path = Path(ctx["abs_path"])
    raw_doc, read_problem = engine_mod.read_document(engine_path)
    if read_problem:
        return plan(target=target_label, document=doc, restart=NEEDS_RESTART,
                    code="engine_unreadable",
                    errors=[read_problem + "；" + _hint(root, ctx, zone)])
    candidate = copy.deepcopy(raw_doc)
    old_value = candidate.get("display_tz")
    candidate["display_tz"] = zone
    try:
        config_mod.validate(config_mod._deep_merge(config_mod.DEFAULTS, candidate))
    except config_mod.ConfigError as exc:
        return plan(target=target_label, document=doc, restart=NEEDS_RESTART,
                    code="engine_config_invalid",
                    errors=[f"写入后 engine 配置未通过校验：{exc}；"
                            + _hint(root, ctx, zone)])
    dead_present = isinstance(doc, dict) and "display_tz" in doc
    dead_value = doc.get("display_tz") if dead_present else None
    if old_value == zone and not dead_present:
        return plan(target=target_label, document=doc, restart=NEEDS_RESTART,
                    code="no_change", errors=["display_tz 未变化"])
    extra = {
        "old_value": old_value,
        "new_value": zone,
        "old_engine_value": old_value,
        "new_engine_value": zone,
        "engine_target": target_label,
        "engine_source": ctx.get("source") or "",
        "agent_dead_key": ({"path": "config/agent.json", "key": "display_tz",
                            "value": dead_value, "removed": True}
                           if dead_present else None),
    }
    warnings = ["只影响打印；存储一律 UTC（#144 口径）"]
    if dead_present:
        warnings.append(
            f"同时移除 config/agent.json 的历史死键 display_tz={dead_value!r}"
            "（旧写页写入，不生效）")
        agent_new = copy.deepcopy(doc)
        agent_new.pop("display_tz", None)
        extra["extra_files"] = [{
            "rel": "config/agent.json",
            "path": str(Path(root) / "config" / "agent.json"),
            "text": writer.dumps(agent_new).decode("utf-8"),
        }]
    return plan(target=target_label, document=candidate, restart=NEEDS_RESTART,
                warnings=warnings, extra=extra)


def after_apply(root, ctx: dict) -> dict:
    """``saved_value`` / ``effective_value`` / ``restart_required`` after a write."""
    from . import agent_config
    from . import config as config_mod
    from . import workbench_ui_restart

    engine_path = str(ctx.get("abs_path") or "")
    document, _problem = engine_mod.read_document(engine_path)
    saved = document.get("display_tz")
    effective = None
    effective_problem = ""
    if engine_path:
        try:
            cfg = config_mod.load(engine_path, agent_config.overrides())
            effective = cfg.get("display_tz")
        except config_mod.ConfigError as exc:
            effective_problem = str(exc)
    insp_like = {"ok": True, "evidence": {
        "root": str(root),
        "config_path": str(Path(root) / "config" / "agent.json"),
        "engine_config": dict(ctx),
    }}
    state = workbench_ui_restart.restart_state(insp_like)
    pending = state.get("restart_pending")
    out = {"saved_value": saved, "effective_value": effective,
           "restart_required": pending is not False,
           "restart_state": state}
    if effective_problem:
        out["effective_problem"] = effective_problem
    return out


def main(argv=None) -> int:
    """CLI repair path: ``... --root <root> --set display_tz=UTC --confirm``."""
    import argparse

    from . import workbench_config_service as service

    ap = argparse.ArgumentParser(prog="super_agent.workbench_config_display")
    ap.add_argument("--root", required=True)
    ap.add_argument("--engine", default=None)
    ap.add_argument("--set", dest="setting", required=True,
                    help="display_tz=<zone>")
    ap.add_argument("--confirm", action="store_true")
    args = ap.parse_args(argv)
    if not args.setting.startswith("display_tz="):
        raise SystemExit("--set 只支持 display_tz=<zone>")
    zone = args.setting.split("=", 1)[1]
    explicit = args.engine
    if explicit and not Path(explicit).is_absolute() and             str(explicit) not in (engine_mod.DEFAULT_LABEL,
                                  engine_mod.EXTERNAL_LABEL):
        explicit = str(Path(args.root) / explicit)
    ctx = engine_mod.resolve(args.root, explicit=explicit)
    from . import workbench_ui_config as ui_config

    doc, _problem = ui_config.document(
        Path(args.root) / "config" / "agent.json")
    body = {"display_tz": zone}
    if not args.confirm:
        out = service.preview(args.root, doc, "display_tz_update", body,
                              engine=ctx)
    else:
        out = service.apply(args.root, doc, "display_tz_update",
                            {**body, "confirm": True}, engine=ctx)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["after_apply", "display_tz_update", "main", "public_hint"]
