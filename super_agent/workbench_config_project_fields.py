"""Shared field helpers for project-table write operations."""
from __future__ import annotations


def as_list(value):
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value if isinstance(value, list) else []


def as_ints(value):
    out = []
    for item in as_list(value):
        if isinstance(item, bool):
            continue
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            out.append(item)
    return out


def credential_problem(value) -> str:
    if value in (None, ""):
        return ""
    from . import workbench_config_members as members_mod

    return members_mod.credential_pointer_problem(value)


def credential_warning(value) -> str:
    return (f"凭据指针改为 {value!r}：高风险，apply 需 "
            "confirm_credential_change=true；正文只走 project_credential_set")


__all__ = ["as_ints", "as_list", "credential_problem", "credential_warning"]
