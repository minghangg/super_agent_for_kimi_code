"""Read Issue-to-session bindings across qualified and legacy key spellings.

Input: a thread key, project lookups and the explicitly loaded ledger. Output:
ordered candidate keys or one binding dictionary. Failure: no match returns
``{}``; a qualified thread never falls back to another repository's bare issue
number. The engine owns ledger I/O and the project allowlist object.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import issuekey


@dataclass(frozen=True)
class IssueSessionContext:
    """The ledger reader and candidate-key function used for one lookup."""

    load_ledger: Callable[[], dict]
    candidate_keys: Callable[[str], list[str]]


def load_ledger(cfg: dict) -> dict:
    """The ``issue_sessions.json`` map, through the broker's one reader (#129).

    An undeclared root is ``{}``, the same answer the inline reader gave:
    ``SessionStreamNotConfigured`` is a ``FileNotFoundError``, and the map is
    a cross-check, not the source of truth - so an unreadable map must not
    stop the round that reads it.
    """
    from .. import session_broker

    try:
        return session_broker.read_issue_sessions(cfg)
    except OSError:
        return {}


def project_for_repo(projects, repo: str) -> str | None:
    """Return the allowlist project whose normalized repository matches."""
    wanted = issuekey.repo_full(repo)
    if not wanted or projects is None or projects.data is None:
        return None
    for name, entry in projects.data["projects"].items():
        if issuekey.repo_full((entry or {}).get("repo")) == wanted:
            return name
    return None


def candidate_keys(thread: str, *, project_for_repo: Callable[[str], str | None],
                   project_for: Callable[[object], str | None]) -> list[str]:
    """Return qualified, repository-short and project keys, strongest first."""
    text = str(thread or "").strip()
    if not text:
        return []
    keys = [text]
    repo, number = issuekey.split_key(text)
    if number is None:
        return keys

    def add(candidate: str) -> None:
        if candidate and candidate not in keys:
            keys.append(candidate)

    project = project_for_repo(repo) if repo else project_for(number)
    if not repo:
        if project:
            add(f"{project}#{number}")
        return keys
    add(f"{repo.rsplit('/', 1)[-1]}#{number}")
    if project:
        add(f"{project}#{number}")
    return keys


def issue_session_entry(ctx: IssueSessionContext, thread: str) -> dict:
    """Return the first binding in candidate order, or an empty dictionary."""
    ledger = ctx.load_ledger()
    for key in ctx.candidate_keys(thread):
        entry = ledger.get(key)
        if isinstance(entry, dict):
            return entry
    return {}


__all__ = ["IssueSessionContext", "candidate_keys", "issue_session_entry",
           "load_ledger", "project_for_repo"]
