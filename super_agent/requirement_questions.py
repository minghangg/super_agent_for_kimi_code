"""Filing the questionnaire for a published requirement, and its link (#181).

Why a module
------------
``requirement_cli`` publishes packages and prints one ``question_url=`` line.
That line used to be built inline — resolve the AT binding, file the question,
spell the port fallback, build the URL — which is four decisions that have
nothing to do with publishing: two of them moved to :mod:`super_agent.at_store`
and :mod:`super_agent.at_links` in #181, and what is left is this.

It lives apart because ``requirement_cli`` is already over the 300-line target
(319 logic lines before this change), and a new capability must not lengthen an
over-limit file (``worker.md`` §3.1.1 第 0 条: 允许改、严禁回避、边改边打扫).
"""
from __future__ import annotations

from pathlib import Path

from . import at_links, at_store, session_ledger


def _root(state_dir) -> Path:
    """The state root the files live under, from the CLI's own ``--state-dir``."""
    if state_dir:
        return Path(state_dir).expanduser().resolve()
    from . import agent_config
    from . import config as config_mod

    return config_mod.state_root(config_mod.load(overrides=agent_config.overrides()))


def binding_keys(project: str, issue: int, repo: str, requirement_id: str) -> list[str]:
    """Every key that may resolve the current AT, most specific first.

    Three spellings because the binding was written under whichever one the
    launcher had in hand: the requirement id, the project short name, and the
    repository short name. The order is the same one ``session_ledger`` resolves
    in, so "who is the AT" has one answer everywhere.
    """
    return [requirement_id, f"{project}#{issue}",
            f"{repo.rsplit('/', 1)[-1]}#{issue}"]


def current_at(cfg, keys: list[str]) -> dict:
    """The bound AT entry for the first key that names one, else ``{}``."""
    database = session_ledger.load_issue_sessions(cfg)
    for key in keys:
        candidate = database.get(key) or {}
        entry = candidate.get("at") if isinstance(candidate, dict) else {}
        if isinstance(entry, dict) and entry.get("session"):
            return entry
    return {}


def file_and_link(*, state_dir, cfg, project: str, issue: int, repo: str,
                  package: dict, comment_id: int) -> str:
    """File the package's first open question and return the URL it answers on.

    One question per comment: ``at_store.ensure_question`` returns the existing
    file when the same comment and hash already asked, so re-publishing the same
    revision does not hand out a second link to the same question.
    """
    root = _root(state_dir)
    keys = binding_keys(project, issue, repo, str(package["requirement_id"]))
    binding = current_at(cfg, keys)
    qid = at_store.ensure_question(
        root=root, thread=str(package["requirement_id"]), issue=issue,
        comment_id=comment_id, sid=str(binding.get("session") or ""),
        question=str(package["open_questions"][0]), requirement=package,
        binding_keys=keys)
    return at_links.link(root=root, cfg=cfg, qid=qid,
                         port=at_links.port_of(cfg))


__all__ = ["binding_keys", "current_at", "file_and_link"]
