"""Resolve one Issue's flow and synchronize its project's live-issue allowlist.

Input: Source, ProjectAllowlist, project name and explicit Store/clock seams.
Output: ``(selected_flow, error)`` or the allowlist sync result. Failure:
conflicting source labels stop routing; sync failure is visible but does not stop
the guarded round. The engine owns project lookup; this module owns these two
project-runtime decisions.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import flow as flow_mod


@dataclass(frozen=True)
class SyncContext:
    store: object
    now: Callable[[], str]


def flow_selection(source, projects, issue: int, project: str | None) -> tuple[str, str]:
    """Read the source's labels, falling back to the project's declared mode."""
    entry = projects.project(project) if projects else None
    default_at = bool((entry or {}).get("at_mode", False))
    try:
        selected = source.flow(issue) if callable(
            getattr(source, "flow", None)) else ""
    except flow_mod.FlowError as exc:
        return "invalid", str(exc)
    if selected == flow_mod.AT:
        return flow_mod.AT, ""
    if selected == flow_mod.STANDARD:
        return flow_mod.STANDARD, ""
    return (flow_mod.AT if default_at else flow_mod.STANDARD), ""


def sync_issues(ctx: SyncContext, projects, project: str | None, issue_numbers,
                summary: dict) -> dict:
    """Keep ``allowlist.issues`` equal to the issues the source returned.

    The source has already dropped held and closed issues, so ``issue_numbers``
    is "what is live right now". Only the project that owns the polled
    repository is touched: a second project's numbers are somebody else's state
    and this engine cannot see them.

    A write failure is reported into ``summary["warnings"]`` and the round
    carries on: the allowlist is a guard, and a guard that cannot be refreshed
    must not stop the work it guards.
    """
    if projects is None or project is None:
        return {"skipped": "no project owns this repository"}
    result = projects.sync_issues(project, issue_numbers)
    if result.get("error"):
        summary.setdefault("warnings", []).append(
            f"allowlist.sync: {result['error']}")
        ctx.store.log_event({"type": "allowlist.sync_failed", "at": ctx.now(),
                             "project": project, "error": result["error"],
                             "level": "warn", "consumers": ["doctor"]})
    elif result.get("changed"):
        ctx.store.log_event({
            "type": "allowlist.synced", "at": ctx.now(), "project": project,
            "issues": sorted(int(number) for number in (issue_numbers or []))})
    return result


def finish_index(ctx: SyncContext, index: dict, *, round_result,
                 meta: dict) -> bool:
    """Complete the round's index **in memory**; ``False`` means it may not be saved.

    Three decisions, kept together because they are one question ("is this
    index still a true statement?"):

    * **May it be written?** An index that could not be read is never replaced
      by the skeleton the reader fell back to - the store's own verdict decides,
      not the caller's intent.
    * **What is merged back?** The dismissal side table is monotonic, so unioning
      whatever is on disk now keeps a ``resolve`` run during this round from
      being overwritten.
    * **What may ``run_count`` claim?** It moves only for a round that both
      collected and consumed everything: the close-reconcile streak and the
      stall watchdogs read it, so a partial round that bumped it would advance
      both on evidence that does not exist.

    The save itself is :func:`save_index`, called once by the round after close
    reconciliation (P7-2): that pass adds to this same object, and the round
    pays for one write instead of two.
    """
    from .. import needs
    from . import round as round_mod

    if not ctx.store.index_writable:
        return False
    needs.merge_into(index, ctx.store.load_index())
    index["meta"].update({"updated_at": ctx.now(), **meta})
    round_mod.complete_round(index, round_result)
    return True


def save_index(ctx: SyncContext, index: dict, cursor: dict) -> bool:
    """Persist this round's index and cursor, once (P7-2).

    One call per round, placed where bytes leave the process: the round builds
    the index in memory (``_write_index``), close reconciliation adds to the
    same object, and this writes it. The earlier shape saved here *and* again
    after reconciliation, which rewrote a file that can hold every assignment
    for a change the same object already carried.

    ``index_writable`` is asked here rather than trusted from the caller: the
    gate that refuses to overwrite an unreadable index must sit at the write,
    not at the intent. ``False`` means nothing was written.
    """
    if not ctx.store.index_writable:
        return False
    ctx.store.save_index(index)
    ctx.store.save_cursor(cursor)
    return True


__all__ = ["SyncContext", "finish_index", "flow_selection",
           "save_index", "sync_issues"]
