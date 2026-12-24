"""Shared scaffolding for the #151 configuration-write tests.

Why a module and not per-file copies: the two helpers below were about to live
inside ``test_iss151_config_write.py``, which is already long enough that putting
pure functions there is the "new helper in a big file" pattern ``worker.md`` §3.1
refuses. They are test scaffolding, not product code, so they live beside
``page_support.py`` rather than inside ``super_agent``.

``plan_for`` takes the case rather than asserting on its own: a refused plan still
carries its restart class, which is what the restart criterion asks about, and
whether a particular fixture is complete is the case's business, not this
helper's.
"""
from __future__ import annotations

#: One request body per operation: the smallest body that reaches the planner.
#: A missing entry is a KeyError on purpose — a new operation must be described
#: here before its restart class can be checked.
BODIES = {
    "project_add": {"name": "acme", "repo": "acme/acme"},
    "project_remove": {"name": "demo"},
    "project_update": {"name": "demo", "mode": "assist"},
    "role_update": {"role": "worker", "aliases": ["wk2"]},
    "display_tz_update": {"display_tz": "UTC"},
    "engine_update": {"bus.port": 58901},
    "gh_projects_update": {"project": "demo", "repo": "owner/demo"},
    "ctx_gate_update": {"refuse": 0.65},
    "model_update": {"role": "qa", "model": "m", "effort": "high"},
    "model_rotation_update": {"rotation": "m,high"},
    # #180: the two model operations now have a project dimension. The clear one
    # names a project that has no override — a refused plan still carries its
    # restart class, which is all this table is asked for.
    "model_project_clear": {"project": "demo", "role": "qa"},
    "trash_root_update": {"trash_root": "recycle"},
    "config_import": {"files": {"config/agent.json": {"paths": {"state_dir": "data"}}}},
    "ledger_import": {"repo": "owner/demo", "text": ""},
    # #179: the two root writes and the rule import. The paths need not exist --
    # a planner answers its restart class even when it refuses the body, which is
    # what the restart criterion asks about.
    "charter_repo_root_update": {"repo_root": "rules-workbench"},
    "charter_project_root_update": {"project_root": "rules-project"},
    "rules_import": {"rules": {"repo": {"worker.md": "# worker\n"}}},
    "legacy_ui_keys_migrate": {},
}


def write_body_cap() -> int:
    """The service's own body cap, read from it so the two cannot drift."""
    from super_agent import workbench_ui_write as write_mod

    return write_mod.MAX_BODY


def plan_for(case, operation: str) -> dict:
    """Preview ``operation`` through ``case``; return ``{restart, ok, code}``.

    ``case`` is a ``unittest`` instance with ``preview()``; the helper uses its
    ``assertIn`` so a failure is reported as a test failure with the body.
    """
    status, out = case.preview(operation, BODIES[operation])
    case.assertIn(status, (200, 400), out)
    return {"restart": out["evidence"]["restart"], "ok": out["ok"],
            "code": out["code"]}


__all__ = ["BODIES", "plan_for", "write_body_cap"]
