"""Assemble the read-only doctor report from the individual health checks.

Input: :class:`DoctorContext` snapshots and call-time process/tail readers.
Output: the existing ``checks/external_actions/mode`` dictionary. Failure:
individual checks own their refusal wording; this layer preserves their order,
levels and labels. It never mutates engine or project state.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from .. import issuekey
from . import doctor as checks_mod

process = checks_mod.process


@dataclass(frozen=True)
class DoctorContext:
    """The read-only snapshots and process seam used by the full report."""

    store: object
    cfg: dict
    source: object
    bus: object
    projects: object
    mode: str
    process: Callable[[], tuple]
    tail_events: Callable[..., list]
    malformed_sid_row: str


def report(ctx: DoctorContext) -> dict:
    """Run all checks in the existing order and return the public doctor shape."""
    checks = []

    def add(name: str, ok: bool, detail: str, level: str = "fail",
            label: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail,
                       "level": "ok" if ok else level,
                       "label": "ok" if ok else (label or name)})

    add(*ctx.process())
    source_name = (ctx.cfg.get("github") or {}).get("source")
    add(*checks_mod.bus_check(ctx.bus))
    if source_name == "none":
        add("github", True, "source=none (skipped)")
    else:
        add(*checks_mod.github_check(ctx.source, str(source_name)))
    add(*checks_mod.config(ctx.projects))
    add(*checks_mod.outbox_check(ctx.store))
    add(*checks_mod.waiting_person_check(ctx.store))
    cursor = ctx.store.load_cursor()
    add(*checks_mod.cursor_check(
        cursor, ctx.store.cursor_problem(), issuekey.issue_number))
    warn_rows = [row for row in ctx.tail_events(ctx.store.events_path, limit=500)
                 if row.get("type") == "pm.task_book_conclusion"]
    add(*checks_mod.task_book_check(warn_rows, ctx.cfg.get("display_tz")))
    index = ctx.store.load_index()
    add(*checks_mod.assignments_check(asg_mod.active_assignments(index)))
    add(*checks_mod.supervisor_visibility(
        ctx.cfg, ctx.store.events_path, ctx.malformed_sid_row, ctx.tail_events))
    add(*checks_mod.charters())
    from .. import workbench_ui_legacy

    legacy = workbench_ui_legacy.warnings_for_doc(ctx.cfg)
    if legacy:
        checks.append({"name": "legacy-ui-engine-keys", "ok": True,
                       "detail": "；".join(legacy), "level": "warn",
                       "label": "legacy-ui-engine-keys"})
    counters = ctx.store.load_counters()
    return {"checks": checks,
            "external_actions": int(counters.get("external_actions") or 0),
            "mode": ctx.mode}


__all__ = ["DoctorContext", "process", "report"]
