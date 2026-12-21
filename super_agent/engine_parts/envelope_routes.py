"""Build and log one comment's envelope on the production path.

Input: a comment, triage state and :class:`EnvelopeContext`. Output: the envelope
and one built/none/unknown/rejected event. Identity comes only from the verified
role seam, never from body text; legacy bare threads use ``project`` instead of
inventing a qualified thread. The engine owns session maps and the Store.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import envelope, issuekey, markers

#: ``_triage`` state → envelope type (``envelope.TYPES``, #92 §A.1).
#: ``ignored``/``needs_person`` have no envelope type of their own: the message
#: that produced them already carried one (a task book is ``pm_task``, a
#: ``[blocked]`` note is ``escalation``), so the map falls back to the first
#: line. ``unknown`` is deliberately absent - ``""`` is what the refusal logs.
ENVELOPE_TYPES = {"delivery": "delivery", "review": "review",
                  "pm_verdict": "pm_verdict", "pm_task": "pm_task",
                  "at_verdict": "at_verdict", "note": "note"}


@dataclass(frozen=True)
class EnvelopeContext:
    """The public Store and call-time identity/project readers."""

    store: object
    verified_role: Callable[[str, dict], str]
    project_for: Callable[[object], str | None]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build(ctx: EnvelopeContext, thread: str, comment: dict, state: str) -> dict:
    """The message's envelope, built from the whitelist - **not from its body**.

    ``from_role`` comes from the context's ``verified_role`` seam, which asks the
    session-key whitelists. **The body is never read for identity**: a comment
    that writes ``[WK:<somebody else's key>]`` names that key in
    ``claimed_name`` and still gets ``from_role=""``, because the whitelist said
    no (§D.2).

    ``legacy_map`` answers from the first line; the engine's own triage verdict
    wins where the two differ, because the engine is what routes. A ``logged``
    line that opens with a bracketed marker is the one shape the map must not
    call "note": it is an unknown marker (§C.3) - **unless the map declared an
    answer**: since #165 a five-part title the QA/PM parsers declined (the
    supervisor's own ``退回``) carries a type from the coverage table, and
    clearing it here would put the wake chain back in the state #165 fixes.
    """
    body = str(comment.get("body") or "")
    repo, issue = issuekey.split_key(thread)
    bare = issuekey.is_legacy(thread)          # ``"42"``: no repo configured
    env = envelope.legacy_map(
        body, repo=repo, issue=issue if issue is not None else 0,
        cid=int(comment.get("id") or 0),
        thread="" if bare else thread,
        thread_scope="none" if bare else "issue",
        from_role=ctx.verified_role(thread, comment))
    if bare:
        # A legacy numeric thread names no repository, so it has no
        # ``owner/repo#N`` to validate against. It is still an issue-shaped
        # message, so it carries the coordinate in ``project`` rather than
        # pretending ``thread`` can hold a bare number (§附).
        env["project"] = ctx.project_for(issue) or ""
    declared = bool(env.get("type") or env.get("declared_kind"))
    if (state == "logged" and not declared
            and envelope.looks_like_marker(markers.first_line(body))):
        env["type"] = ""
    elif env.get("type") == "note" and state not in ("logged", ""):
        env["type"] = ENVELOPE_TYPES.get(state, env["type"])
    return env


def record(ctx: EnvelopeContext, thread: str, comment: dict, state: str) -> dict:
    """Log the envelope, or the refusal that stopped it - one event either way.

    A refusal is **visible**, which is the whole point: before this, a malformed
    message was indistinguishable from a healthy one (#92 §A.5 反例 2／3). The
    event carries no body and no ``claimed_name`` - a key name in a log is still
    a credential (RULES §37).

    Returns the envelope (#165): the caller needs the type to decide whether the
    supervisor's own action has to wake the PM, and rebuilding it there would
    read the body twice and could disagree with what was logged.
    """
    env = build(ctx, thread, comment, state)
    cid = int(comment.get("id") or 0)
    if not str(env.get("type") or ""):
        if str(env.get("declared_kind") or "") == "not_needed":
            # A legal action that never had an envelope (``接单``/``交接*``/
            # ``已归档``). The receipt sentinel already carries it, so one
            # ``envelope.unknown`` row per receipt is the noise the user
            # rejected. One ``envelope.none`` row keeps it countable without
            # calling it a defect.
            ctx.store.log_event({
                "type": "envelope.none", "at": _now(), "thread": thread,
                "comment_id": cid, "action": env.get("declared_action") or "",
                "role": env.get("declared_role") or ""})
            return env
        marker = env.get("unknown_marker") or {}
        repo, issue = issuekey.split_key(thread)
        ctx.store.log_event({
            "type": "envelope.unknown", "at": _now(), "repo": repo,
            "issue": issue if issue is not None else 0, "comment_id": cid,
            # Comes from the envelope the map built, so the line is hashed once
            # and the body is never re-read here (#92 P2-1).
            "first_line_sha1": marker.get("first_line_sha1")
            or envelope.first_line_sha1(str(comment.get("body") or "")),
        })
        return env
    ok, reason = envelope.validate(env)
    if not ok:
        ctx.store.log_event(envelope.rejected_event(env, reason))
        return env
    ctx.store.log_event({
        "type": "envelope.built", "at": env.get("created_at"),
        "message_id": env["message_id"], "kind": env["type"],
        "thread": env["thread"], "thread_scope": env["thread_scope"],
        "from_role": env["from_role"], "assignment_id": env["assignment_id"],
        "comment_id": (env.get("payload_ref") or {}).get("cid"),
        "receipt_required": env["receipt_required"],
        "steer_required": env["steer_required"],
    })
    return env


__all__ = ["ENVELOPE_TYPES", "build", "record"]
