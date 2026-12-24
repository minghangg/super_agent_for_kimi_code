"""Control-payload preparation for deployment exports (V4 §7.1)."""
from __future__ import annotations

import json
from pathlib import Path

from . import deployment_external as external_mod
from . import deployment_manifest as manifest_mod
from . import deployment_select as select_mod


def source_doc(base: Path) -> dict:
    """The deployment document (tolerant: absent/invalid means defaults)."""
    from . import agent_config

    path = Path(base) / "config" / "agent.json"
    if not path.is_file():
        return {}
    try:
        return agent_config.peek(path)
    except (agent_config.AgentConfigError, OSError):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def strip_ui_hash(stage: Path, files: list[dict], warnings: list[str]) -> None:
    """Ordinary migration packages omit workbench_ui.password_hash (V4 §2.3)."""
    rel = "control/config/workbench_ui.json"
    path = Path(stage) / rel
    if not path.is_file():
        return
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    section = doc.get("workbench_ui") if isinstance(doc, dict) else None
    if not isinstance(section, dict) or "password_hash" not in section:
        return
    section.pop("password_hash", None)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    for row in files:
        if row.get("path") == rel:
            row.update(manifest_mod.entry(path, rel))
    warnings.append("普通完整迁移包不含 workbench_ui.password_hash（已剥离）")


def control_payload(base: Path, stage: Path, control: list[str],
                    control_excluded: list[dict], doc: dict, engine_ctx: dict, *,
                    env=None, include_sensitive: bool,
                    warnings: list[str]) -> tuple[list[dict], list[dict], dict]:
    """Copy control files + external members; return files/excluded/allowlist."""
    members, suppress, _warnings = external_mod.collect(
        base, doc, engine_ctx, control, env=env)
    if suppress:
        control = [rel for rel in control if rel not in suppress]
    files = select_mod.copy_selected(base, stage / "control", control,
                                     prefix="control")
    if not include_sensitive:
        strip_ui_hash(stage, files, warnings)
    if members:
        files.extend(external_mod.stage_members(stage, members))
    excluded = [{"path": f"control/{r['path']}", "reason": r["reason"]}
                for r in control_excluded if r["path"] not in suppress]
    active_allow = external_mod.active_allowlist(stage, {"files": files})[0]
    return files, excluded, active_allow


__all__ = ["control_payload", "source_doc", "strip_ui_hash"]
