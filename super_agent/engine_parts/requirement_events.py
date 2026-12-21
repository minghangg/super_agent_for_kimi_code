"""Validate requirement-scoped events and select their worker Assignment.

Input: index records, comment markers and explicit attribution/flow seams.
Output: the requirement projection, a current package, an error string or the
referenced Assignment. Failure: missing, stale, ambiguous or unapproved
references never select work. The engine owns identity; this module owns the
revision/hash matching and candidate order.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from .. import flow as flow_mod
from .. import requirements

NO_MATCH = "no active Assignment matches the requirement reference"


@dataclass(frozen=True)
class RequirementContext:
    """The call-time attribution and flow decisions used by this domain."""

    at_verified: Callable[[str, dict], bool]
    supervisor_verified: Callable[[dict], bool]
    at_mode: Callable[[int], bool]


def save_projection(store, index: dict, key, now) -> None:
    """Persist the projection; a write failure is logged, never raised.

    A requirement package is a projection of the issue comments, so it can be
    rebuilt; a store that cannot write it (a read-only root, a full disk) must
    not lose the round that just consumed the comments. The row names the
    thread so a person can re-publish by hand.
    """
    from .. import requirements

    try:
        requirements.save_projection(store.root, index["requirements"])
    except OSError as exc:
        store.log_event({
            "type": "requirement.projection_write_failed",
            "at": now(), "thread": str(key),
            "error": f"{type(exc).__name__}: {exc}"})


def projection(index: dict) -> dict:
    """Return the mutable projection, repairing only a missing/malformed block."""
    value = index.get("requirements")
    if not isinstance(value, dict):
        value = {"schema_version": requirements.SCHEMA_VERSION,
                 "requirements": {}, "seen_comment_ids": [], "errors": []}
        index["requirements"] = value
    return value


def current(index: dict, thread: str) -> dict | None:
    """Return the current requirement for one thread, if one exists."""
    return requirements.current(index.get("requirements") or {}, thread)


def apply(ctx: RequirementContext, index: dict, thread: str,
          comments: list[dict], history_complete: bool = True) -> dict | None:
    """Rebuild one thread from a complete Issue history and return its current."""
    value = requirements.project_comments(
        comments, projection(index),
        package_verifier=lambda comment: ctx.at_verified(thread, comment),
        approval_verifier=ctx.supervisor_verified,
        history_read_complete=history_complete, history_scope=thread)
    index["requirements"] = value
    return requirements.current(value, thread)


def event_error(ctx: RequirementContext, index: dict, thread: str, issue: int,
                comment: dict, assignment: dict | None = None) -> str:
    """Return why one AT event has no valid approved requirement coordinate."""
    if not ctx.at_mode(issue):
        return ""
    reference = requirements.event_reference(str(comment.get("body") or ""))
    if reference is None:
        return "missing or ambiguous requirement revision marker"
    package = current(index, thread)
    if not package or str(package.get("status")) not in ("approved", "dispatched"):
        return "current requirement revision is not approved"
    if not requirements.reference_matches(reference, package):
        return "event belongs to a stale requirement revision"
    if assignment is not None and not requirements.reference_matches(
            reference, assignment):
        return "event and Assignment requirement revisions differ"
    return ""


def referenced_assignment(ctx: RequirementContext, index: dict, thread: str,
                          issue: int, comment: dict,
                          name: str = "") -> tuple[dict | None, str]:
    """Select a live worker carrying exactly the comment's requirement version."""
    error = event_error(ctx, index, thread, issue, comment)
    if error:
        return None, error
    reference = requirements.event_reference(str(comment.get("body") or ""))
    candidates = []
    for rec in (index.get("assignments") or {}).values():
        if str(rec.get("thread") or "") != thread:
            continue
        if str(rec.get("role") or "") != "worker":
            continue
        if str(rec.get("status") or "") in asg_mod.TERMINAL_STATES + (
                "waiting_requirement",):
            continue
        if name and str(rec.get("session_key") or "") != str(name):
            continue
        if requirements.reference_matches(reference, rec):
            candidates.append(rec)
    if not candidates:
        return None, NO_MATCH
    if name == "" and len(candidates) > 1:
        candidates.sort(key=lambda rec: int(rec.get("delivery_comment_id") or 0),
                        reverse=True)
    return candidates[0], ""


__all__ = ["NO_MATCH", "PreparedContext", "RequirementContext", "apply",
           "current", "event_error", "prepared_error", "projection",
           "referenced_assignment", "save_projection"]


@dataclass(frozen=True)
class PreparedContext:
    """The flow, index and thread readers used before replaying one action."""

    flow_selection: Callable[[object], tuple[str, str]]
    load_index: Callable[[], dict]
    thread_key: Callable[[object], str]
    requirement_current: Callable[[dict, str], dict | None]


def prepared_error(ctx: PreparedContext, rec: dict) -> str:
    """Refuse a prepared action whose flow or requirement version is no longer valid."""
    issue = rec.get("issue")
    selected, flow_error = ctx.flow_selection(issue)
    if flow_error:
        return f"invalid Issue flow: {flow_error}"
    index = ctx.load_index()
    assignment = (index.get("assignments") or {}).get(
        str(rec.get("assignment_id") or ""))
    if assignment is not None and str(assignment.get("status") or "") == "blocked" \
            and assignment.get("flow_hold_reason"):
        return "prepared action Assignment is paused by a flow change"
    if selected != flow_mod.AT:
        return ""
    outer = rec.get("payload") or {}
    payload = outer.get("payload") if isinstance(outer.get("payload"), dict) else outer
    reference = {key: payload.get(key) for key in
                 ("requirement_id", "revision", "requirement_hash")}
    if not all(reference.values()):
        return "AT-mode prepared action has no requirement version"
    thread = str(payload.get("thread") or ctx.thread_key(issue))
    package = ctx.requirement_current(index, thread)
    if not package or str(package.get("status")) not in ("approved", "dispatched"):
        return "prepared action requirement is no longer approved"
    if not requirements.reference_matches(reference, package):
        return "prepared action belongs to a superseded requirement"
    if assignment is not None:
        if str(assignment.get("status") or "") == "waiting_requirement":
            return "prepared action Assignment is waiting for a requirement"
        if not requirements.reference_matches(reference, assignment):
            return "prepared action and Assignment versions differ"
    return ""
