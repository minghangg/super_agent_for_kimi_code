"""Which session keys belong to one thread's role, and where an AT answer goes.

Input: :class:`RoleSessionContext` - the ledger readers, the ``sessions.json``
reader, the archive seams and the problem sink, all resolved per call by the
engine, so an instance-level override is still what runs.

Output: :class:`RoleKeys` (``keys`` plus the read ``problem``) for the QA, PM
and AT tables, the scope names a PM key may carry, and the AT sid.

Failure: an unreadable ``sessions.json`` answers the explicit binding only and
keeps the sentence in ``RoleKeys.problem``; the sink logs it, so "could not
read" never turns into "nobody holds a key". No binding means no recipient,
never another thread's session.

Ownership: the role-key rules live here. The engine owns the per-round caches
(``_session_map``, ``_session_state``), the ledger read and the archive state;
it passes them in and applies nothing returned here.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import envelope, issuekey, sessionkeys
from . import session_keys as session_key_mod
from . import session_truth as session_truth_mod


@dataclass(frozen=True)
class RoleSessionContext:
    """The seams one key lookup may call; every one is bound at call time."""

    load_issue_sessions: Callable[[], dict]
    issue_session_entry: Callable[[str], dict]
    session_map: Callable[..., tuple[dict, str]]
    session_state: Callable[[], dict]
    log_problem: Callable[[str, str], None]
    #: The host's scope answer (its ``_thread_scopes``), so an instance-level
    #: override still wins. ``thread_scopes`` is the default implementation.
    scopes: Callable[[str], set[str]]
    project_for_repo: Callable[[str], str | None]
    project_for: Callable[[object], str | None]
    sid_archived: Callable[[str], bool]
    #: ``None`` when no session API is configured - the AT key then trusts the
    #: stream answer alone, exactly as the inline reader did.
    live_archived: Callable[[str], bool] | None = None


@dataclass(frozen=True)
class RoleKeys:
    """One role's keys for one thread, and the map read that produced them."""

    keys: frozenset[str] = frozenset()
    problem: str = ""

    def as_set(self) -> set[str]:
        """A mutable copy, for the call surface the engine already exposes."""
        return set(self.keys)


def log_map_problem(log_event, now: str, where: str, problem: str) -> None:
    """Write the ``session_map.unreadable`` row, if the problem is a fault."""
    row = session_truth_mod.map_problem_row(where, problem, now)
    if row is not None:
        log_event(row)


def _note(ctx: RoleSessionContext, where: str, problem: str) -> None:
    if problem:
        ctx.log_problem(where, problem)


def thread_scopes(ctx: RoleSessionContext, thread: str) -> set[str]:
    """The names a key of ``thread`` may be scoped by (lower case).

    Two spellings of one thread: the allowlist project that lists the issue,
    and the repository's short name. Digit-only names are dropped - an issue
    number is not a project. The project lookups come from the context, so a
    stub can drive them.
    """
    scopes: set[str] = set()
    repo, number = issuekey.split_key(thread)
    if repo:
        scopes.add(repo.rsplit("/", 1)[-1])
    if number is None:
        return scopes
    project = (ctx.project_for_repo(repo) if repo
               else ctx.project_for(number))
    if project:
        scopes.add(str(project).lower())
    return {s for s in scopes if s and not s.isdigit()}


def qa_keys(ctx: RoleSessionContext, thread: str) -> RoleKeys:
    """This thread's QA keys: the ledger binding, plus live random-tailed keys.

    The explicit ``issue_sessions.json[thread]["qa"]`` entry answers without a
    project name. The map adds ``qa-*`` keys that carry a random tail and are
    still live (not released, session not archived). An unreadable map keeps
    the explicit answer and reports the problem.
    """
    keys: set[str] = set()
    ledger = ctx.load_issue_sessions().get(thread) or {}
    if isinstance(ledger, dict):
        keys |= session_key_mod.ledger_keys(ledger, "qa")
    data, problem = ctx.session_map()
    if problem:
        _note(ctx, "_qa_session_keys", problem)
        return RoleKeys(frozenset(keys), problem)
    state = ctx.session_state()
    keys |= session_key_mod.keys_from_map(
        data, "qa", released=state.get("released") or (),
        sessions=state.get("sessions") or {})
    return RoleKeys(frozenset(keys))


def pm_keys(ctx: RoleSessionContext, thread: str) -> RoleKeys:
    """This thread's PM keys: the ledger binding, plus scoped random-tailed keys.

    The fallback needs both a random tail and a scope of *this* thread: the
    prefix is public, so the tail is what says a key was issued, and the scope
    is what says it is this project's. No scope means no fallback at all.
    """
    keys: set[str] = set()
    entry = ctx.issue_session_entry(thread).get("pm")
    if isinstance(entry, dict):
        for field in ("name", "session"):
            value = str(entry.get(field) or "")
            if value:
                keys.add(value)
    scopes = ctx.scopes(thread)
    if not scopes:
        return RoleKeys(frozenset(keys))
    data, problem = ctx.session_map()
    if problem:
        _note(ctx, "_pm_session_keys", problem)
        return RoleKeys(frozenset(keys), problem)
    state = ctx.session_state()
    keys |= session_key_mod.keys_from_map(
        data, "pm", released=state.get("released") or (),
        sessions=state.get("sessions") or {},
        accept=lambda name, sid: any(
            sessionkeys.scoped_by(name, "pm", scope) for scope in scopes))
    return RoleKeys(frozenset(keys))


def at_keys(ctx: RoleSessionContext, thread: str) -> RoleKeys:
    """This thread's AT keys: the ledger binding, plus live random-tailed keys.

    A bound AT whose session is archived is dropped from the binding side; the
    map side applies the same two filters as PM and QA, plus the server
    read-back when a session API exists.
    """
    keys: set[str] = set()
    ledger = ctx.issue_session_entry(thread)
    if isinstance(ledger, dict):
        at_entry = ledger.get("at")
        bound_sid = str((at_entry or {}).get("session") or "") \
            if isinstance(at_entry, dict) else ""
        if not (bound_sid and ctx.sid_archived(bound_sid)):
            keys |= session_key_mod.ledger_keys({"at": at_entry}, "at")
    data, problem = ctx.session_map()
    if problem:
        _note(ctx, "_at_session_keys", problem)
        return RoleKeys(frozenset(keys), problem)
    state = ctx.session_state()
    keys |= session_key_mod.keys_from_map(
        data, "at", released=state.get("released") or (),
        sessions=state.get("sessions") or {},
        accept=lambda name, sid: not (sid and ctx.live_archived is not None
                                      and ctx.live_archived(sid)))
    return RoleKeys(frozenset(keys))


def at_sid(ctx: RoleSessionContext, thread: str) -> str:
    """The AT session this thread's answer goes to, or ``""``.

    Only the thread's own ledger binding counts - there is no fallback to "the
    first ``at-*`` key", because that answers *an* AT, not *this* thread's, and
    a wrong recipient is the one failure nobody can see. An archived binding is
    no recipient either.
    """
    entry = ctx.issue_session_entry(thread).get("at")
    if isinstance(entry, dict) and str(entry.get("session") or ""):
        sid = str(entry["session"])
        return "" if ctx.sid_archived(sid) else sid
    return ""


@dataclass(frozen=True)
class VerificationContext:
    """The four call-time attribution checks used by envelope construction."""

    pm: Callable[[str, dict], bool]
    review: Callable[[str, dict], bool]
    at: Callable[[str, dict], bool]
    delivery: Callable[[str, dict], bool]


def attributed(keys: set[str], comment: dict) -> bool:
    """A named comment is attributed only when its key is in the exact set."""
    claimed = str(comment.get("session_key") or "")
    return bool(claimed and claimed in keys)


def worker_attributed(entry, comment: dict) -> bool:
    """Check the comment key against the thread's explicitly bound worker name."""
    if not isinstance(entry, dict):
        return False
    bound = str(entry.get("name") or "")
    claimed = str(comment.get("session_key") or "")
    return bool(bound and claimed and claimed == bound)


def verified_role(ctx: VerificationContext, thread: str, comment: dict) -> str:
    """Return the role proved by the first matching binding, else ``""``."""
    claimed = str(comment.get("session_key") or "")
    for verified in (ctx.pm(thread, comment), ctx.review(thread, comment),
                     ctx.at(thread, comment), ctx.delivery(thread, comment)):
        if verified:
            return envelope.from_role_of(claimed, "", verified=True)
    return ""
