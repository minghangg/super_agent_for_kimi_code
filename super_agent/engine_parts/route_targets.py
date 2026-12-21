"""Resolve the PM recipient and the Assignment judged by a QA review.

Input: explicit contexts containing the ledger, session-map and requirement
readers. Output: the existing PM target dictionary, or ``(assignment, error)``.
Failure: unreadable session maps stay visible; zero or ambiguous QA targets
return a reason instead of guessing. The engine owns the readers and caches;
this module owns only target selection.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import issuekey, requirements, sessionkeys
from . import pm_verdict as pm_verdict_mod

REVIEW_TARGET_STATES = pm_verdict_mod.REVIEW_TARGET_STATES


@dataclass(frozen=True)
class PmTargetContext:
    """The call-time readers needed to resolve one thread's PM."""

    issue_session_entry: Callable[[str], dict]
    project_for_repo: Callable[[str], str | None]
    project_for: Callable[[object], str | None]
    session_map: Callable[[], tuple[dict, str]]
    log_event: Callable[[dict], None]
    now: Callable[[], str]


@dataclass(frozen=True)
class ReviewTargetContext:
    """The requirement gates needed to select one review target."""

    at_mode: Callable[[int], bool]
    referenced_assignment: Callable[[dict, str, int, dict], tuple]


def pm_target(ctx: PmTargetContext, thread: str, issue: int) -> dict:
    """Resolve the issue PM, else the current project PM."""
    ledger = ctx.issue_session_entry(thread)
    entry = ledger.get("pm") if isinstance(ledger, dict) else None
    sid = str((entry or {}).get("session") or "") if isinstance(entry, dict) else ""
    repo, _number = issuekey.split_key(thread)
    project = ctx.project_for_repo(repo) or ctx.project_for(issue) or ""
    if not sid:
        data, problem = ctx.session_map()
        if problem:
            ctx.log_event({
                "type": "session_map.unreadable", "at": ctx.now(),
                "where": "_pm_target", "detail": problem})
        scope = repo.rsplit("/", 1)[-1].lower() if repo else project
        key = sessionkeys.preferred_key(data, "pm", scope)
        entry = (data.get(key) or {}) if key else {}
        sid = str(entry.get("id") or entry.get("session") or "")
    return {"project": project, "pm_sid": sid, "target_role": "pm"}


def review_target(ctx: ReviewTargetContext, index: dict, thread: str, issue: int,
                  comment: dict) -> tuple[dict | None, str]:
    """Return the worker delivery under review, or the exact QA Assignment."""
    assignment = None
    requirement_error = ""
    at_mode = ctx.at_mode(issue)
    if at_mode:
        assignment, requirement_error = ctx.referenced_assignment(
            index, thread, issue, comment)
        if assignment is not None:
            return assignment, ""
        if requirement_error != "no active Assignment matches the requirement reference":
            return None, requirement_error
    candidates = [rec for rec in (index.get("assignments") or {}).values()
                  if str(rec.get("thread") or "") == thread
                  and str(rec.get("role") or "") == "worker"
                  and rec.get("delivery_comment_id") is not None
                  and str(rec.get("status") or "") in REVIEW_TARGET_STATES + ("close_reconcile",)]
    if candidates:
        return max(candidates,
                   key=lambda r: int(r.get("delivery_comment_id") or 0)), ""
    reviewer = str(comment.get("session_key") or "")
    reference = requirements.event_reference(str(comment.get("body") or ""))
    candidates = []
    for rec in (index.get("assignments") or {}).values():
        if str(rec.get("thread") or "") != thread:
            continue
        if str(rec.get("role") or "") != "qa":
            continue
        if str(rec.get("session_key") or "") != reviewer:
            continue
        if str(rec.get("status") or "") not in REVIEW_TARGET_STATES:
            continue
        if at_mode and not requirements.reference_matches(reference, rec):
            continue
        candidates.append(rec)
    if len(candidates) == 1:
        return candidates[0], ""
    if len(candidates) > 1:
        return None, "multiple QA Assignments match the review"
    return None, requirement_error or "no active worker assignment"


__all__ = ["PmTargetContext", "ReviewTargetContext", "pm_target",
           "review_target"]
