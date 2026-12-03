"""The questionnaire, read for the workbench: one row per question, per project.

Why this module exists (#181)
-----------------------------
#157 moved the questionnaire (D) into the workbench (E): the page that shows a
project's work also has to say 「这个项目有 N 份问卷待答」 and carry a link into
the question, without the reader following a bare URL from an Issue comment.

The files are already there — :mod:`super_agent.at_store` writes one JSON per
question under ``<root>/atserve/questions`` — so this module is a **read model**:
no HTTP, no transport, no write. It answers three questions a page asks:

* **which project does this question belong to?** The record's ``thread`` is
  ``owner/repo#N``; the repository half is matched against the allowlist, the
  same way the assignment ledger is attributed. A question whose thread names no
  listed repository is counted **unattributed**, never guessed into a project —
  a silent drop is how a project's badge stops adding up to the total.
* **is it still answerable?** :func:`super_agent.at_store.stale_reason` against
  the current requirement projection. Stale is its own state (the page says 已过期),
  not "pending": a question nobody can answer is not a question waiting on you.
* **is it answered?** ``submitted`` is the engine's record that the send happened.
  ``status`` alone would show ``answered`` for a document whose send failed, and
  that is the one lie this feature must not tell.

**A missing directory is an empty list with a reason, not a refusal.** Before the
first question is ever filed ``atserve/questions`` does not exist, and a red box
on every page would be noise about a deployment that has simply never asked
anything. A directory that exists but holds unreadable files is counted as
``unreadable`` and printed apart — that one *is* a fact about the deployment.
"""
from __future__ import annotations

from pathlib import Path

from . import at_store, issuekey, requirements

#: The three states a row can be in, in the order the page prints them.
PENDING = "pending"
STALE = "stale"
SUBMITTED = "submitted"

#: Row states, and the word each one prints. One table, so a page cannot label
#: ``stale`` as 「待答」 by accident.
STATE_WORDS = {PENDING: "待答", STALE: "已过期", SUBMITTED: "已答"}


def _root(insp: dict) -> Path:
    return Path(insp["evidence"]["root"])


def projection(root) -> dict:
    """The requirement projection this deployment has, or an empty one."""
    return requirements.load_projection(root)


def _state(record: dict, current) -> tuple[str, str]:
    """``(state, reason)`` for one record; ``reason`` is why it is not pending."""
    stale = at_store.stale_reason(record, current)
    if stale:
        return STALE, stale
    if record.get("submitted"):
        return SUBMITTED, ""
    return PENDING, ""


def rows(root, current=None) -> dict:
    """Every question on disk, newest first, plus what could not be read.

    ``current`` is the requirement lookup; ``None`` builds it once from this
    root so a page does not re-read the projection per record.
    """
    if current is None:
        cached = projection(root)
        current = lambda requirement_id: requirements.current(cached, requirement_id)
    directory = Path(root).joinpath(*at_store.QUESTIONS_DIR)
    out = {"path": directory.as_posix(), "exists": directory.is_dir(),
           "rows": [], "unreadable": 0}
    if not directory.is_dir():
        return out
    for path in sorted(directory.glob("*.json")):
        record = at_store.load(root, path.stem)
        if record is None:
            out["unreadable"] += 1
            continue
        state, reason = _state(record, current)
        out["rows"].append({"id": str(record.get("id") or path.stem),
                            "thread": str(record.get("thread") or ""),
                            "issue": record.get("issue"),
                            "revision": record.get("revision") or 0,
                            "question": str(record.get("question") or ""),
                            "state": state,
                            "reason": reason,
                            "created_at": str(record.get("created_at") or ""),
                            "submitted_at": str(record.get("submitted_at") or "")})
    out["rows"].sort(key=lambda row: row["created_at"], reverse=True)
    return out


def repo_of(thread: str) -> str:
    """The repository half of a thread, lower-cased; ``""`` when it names none."""
    repo, _number = issuekey.split_key(thread)
    return repo.lower()


def counts(root, listed: dict, current=None) -> dict:
    """``{ok, path, by_repo, unattributed, unreadable, total}`` for the badges.

    ``listed`` is the allowlist answer (``{"ok", "rows": [{"name", "repo"}]}``).
    A project with no question is ``0`` — a real zero; only an unreadable file
    count is 「—」, and the page prints that apart.

    **Only a question somebody can answer counts as 待答.** ``submitted`` was
    always skipped; ``stale`` must be too — the page for it answers 410 and shows
    no form, so a badge counting it sends the reader to a door that will not
    open (#181 QA P1). The state each question is in stays visible in
    :func:`rows` and on the list page; it just does not inflate this number.
    """
    found = rows(root, current)
    by_repo: dict[str, int] = {}
    if listed.get("ok"):
        for entry in listed.get("rows") or []:
            key = issuekey.repo_full(entry.get("repo")).lower()
            if key:
                by_repo[key] = 0
    unattributed = 0
    for row in found["rows"]:
        if row["state"] != PENDING:
            continue
        repo = repo_of(row["thread"])
        if repo and repo in by_repo:
            by_repo[repo] += 1
        else:
            # The thread names no listed repository: the file cannot say which
            # project this belongs to, and guessing would put the badge on a
            # project that never asked.
            unattributed += 1
    return {"ok": True, "path": found["path"], "by_repo": by_repo,
            "unattributed": unattributed, "unreadable": found["unreadable"],
            "total": len(found["rows"])}


def for_project(root, repo: str, current=None) -> dict:
    """One project's questions, plus the unattributed ones it cannot claim.

    ``repo`` is the project's ``owner/repo``; the rows kept are the ones whose
    thread names it. Questions still waiting (``pending``) come first, then the
    stale ones, then the answered ones — the order a reader works in.
    """
    wanted = issuekey.repo_full(repo).lower()
    found = rows(root, current)
    mine = [row for row in found["rows"] if repo_of(row["thread"]) == wanted]
    order = {PENDING: 0, STALE: 1, SUBMITTED: 2}
    mine.sort(key=lambda row: (order.get(row["state"], 3),
                               row["created_at"]))
    return {"ok": True, "path": found["path"], "rows": mine,
            "unreadable": found["unreadable"],
            "pending": len([row for row in mine if row["state"] == PENDING])}


def one(root, qid: str, current=None) -> dict:
    """One question for its page, with the reason it cannot be answered.

    Returns ``{"ok": False, "code": "question_unknown"}`` for an id that names no
    file: the caller answers 404 rather than rendering an empty form, because a
    form that accepts input and then fails is worse than "no such question".
    """
    record = at_store.load(root, qid)
    if record is None:
        return {"ok": False, "code": "question_unknown",
                "errors": [f"没有问卷 {qid!r}：文件不存在或读不出"], "warnings": []}
    if current is None:
        cached = projection(root)
        current = lambda requirement_id: requirements.current(cached, requirement_id)
    state, reason = _state(record, current)
    interaction = record.get("interaction") or {}
    return {"ok": True, "id": str(record.get("id") or qid),
            "thread": str(record.get("thread") or ""),
            "issue": record.get("issue"),
            "revision": record.get("revision") or 0,
            "requirement_id": str(record.get("requirement_id") or ""),
            "objective": str(record.get("objective") or ""),
            "question": str(record.get("question") or ""),
            "state": state, "reason": reason,
            "created_at": str(record.get("created_at") or ""),
            "submitted_at": str(record.get("submitted_at") or ""),
            "answer": str(record.get("answer") or ""),
            "choice_labels": list(record.get("choice_labels") or []),
            "interaction": {"options": list(interaction.get("options") or []),
                            "choice_mode": str(interaction.get("choice_mode") or ""),
                            "allow_custom": interaction.get("allow_custom", True)},
            "warnings": []}


def tally(root, listed: dict, current=None) -> dict:
    """``{pending, by_repo, unattributed, unreadable, path, total}`` — the badge.

    One question, one answer: the overview's headline, each project row's badge
    and the ``/questions`` page all read this, so three places cannot print three
    numbers for one deployment.
    """
    found = counts(root, listed, current)
    return {"pending": sum(found["by_repo"].values()) + found["unattributed"],
            "by_repo": found["by_repo"], "unattributed": found["unattributed"],
            "unreadable": found["unreadable"], "path": found["path"],
            "total": found["total"]}


def attach(rows: list[dict], root, listed: dict, current=None) -> list[dict]:
    """Each summary row plus its project's pending count, as a **copy**.

    A copy rather than a mutation: ``workbench_ui_projects.summary``'s rows are
    also handed to the #178 page through ``page_view``, and a key written here
    would leak into a view that never asked for it.
    """
    by_repo = counts(root, listed, current)["by_repo"]
    return [{**row,
             "questions_pending": by_repo.get(
                 issuekey.repo_full(row.get("repo")).lower())}
            for row in rows]


__all__ = [
    "PENDING",
    "STALE",
    "STATE_WORDS",
    "SUBMITTED",
    "attach",
    "counts",
    "for_project",
    "one",
    "projection",
    "repo_of",
    "rows",
    "tally",
]
