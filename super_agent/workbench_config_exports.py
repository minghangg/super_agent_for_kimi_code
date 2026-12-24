"""Read-only export operations for the configuration service."""
from __future__ import annotations

from pathlib import Path

from . import workbench_engine_config as engine_mod
from .workbench_result import result


def export(root, doc: dict, operation: str, body: dict, *, engine=None) -> dict:
    """Build one export's text; reads only."""
    if operation == "ledger_export":
        from . import workbench_ledger_io as ledger_io
        from . import workbench_ui_config as ui_config

        path = ui_config.runtime_file(root, doc, Path(root) / "config" / "agent.json",
                                      ledger_io.LEDGER_NAME)
        if path is None:
            return result("ledger_export", ok=False, code="ledger_missing",
                          errors=[f"找不到 {ledger_io.LEDGER_NAME}"])
        return ledger_io.export(path, repo=str(body.get("repo") or ""),
                               since=str(body.get("since") or ""),
                               until=str(body.get("until") or ""))
    if operation == "config_export":
        from . import workbench_config_io as cfg_io

        with engine_mod.use(engine_mod.context(root, engine)):
            return cfg_io.export(
                root, doc,
                include_sensitive=(isinstance(body, dict)
                                   and body.get("include_sensitive") is True))
    if operation == "charter_layers_view":
        from . import workbench_config_charter as charter_ops

        return charter_ops.read_layers(root, doc)
    return result("config_export", ok=False, code="unknown_operation",
                  errors=[f"没有这个导出操作 {operation!r}"])


__all__ = ["export"]
