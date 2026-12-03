"""Filing a questionnaire for an AT ``questions`` frame, and its link.

Why a module (#181)
-------------------
``Engine._at_question_url`` decided four things at once: which port the link
names, which AT session this thread's question belongs to, what the question text
is, and where the file goes. Only the second and third need the engine — the rest
is a pure function of (root, cfg, thread, issue, cid, sid, binding keys), and
``worker.md`` §四 puts exactly that shape in a module of its own.

It also keeps ``engine.py`` from growing: the engine is far over the 300-line
target, so the change that had to touch it (the link now points at the workbench,
#181) hands the body over instead of adding to it. The engine keeps a one-line
method that calls :func:`file_question`, so its call sites and tests are
unchanged.
"""
from __future__ import annotations

from pathlib import Path

from .. import at_links, at_store


def question_text(verdict: dict) -> str:
    """The question a ``questions`` verdict asks.

    An AT-mode verdict carries the requirement package, and the package's first
    open question is what the AT actually asked; the frame's own ``line`` is the
    fallback for a legacy verdict with no package.
    """
    requirement = verdict.get("_requirement") or {}
    if requirement.get("open_questions"):
        return str(requirement["open_questions"][0])
    return str(verdict.get("line") or "")


def file_question(*, root, cfg: dict, thread: str, issue: int, cid: int,
                  at_sid: str, binding_keys: list[str],
                  verdict: dict) -> str:
    """File the question and return the URL it is addressed by.

    **Filing does not need the service to be up**: it is one file under
    ``<root>/atserve/questions``, and the frame still carries the link when the
    page is down, because "the question exists and here is where it lives" is
    true either way. The page then answers plainly instead of the reader being
    shown a submission that never happened.

    ``OSError`` is **not** caught here: the caller records ``at.question_unfiled``
    with the thread and cid, because that event is the engine's own diagnosis and
    a pure function has no event stream to write to.
    """
    qid = at_store.ensure_question(
        root=Path(root), thread=thread, issue=int(issue), comment_id=int(cid),
        sid=str(at_sid or ""), question=question_text(verdict),
        requirement=verdict.get("_requirement"), binding_keys=binding_keys)
    return at_links.link(root=root, cfg=cfg, qid=qid,
                         port=at_links.port_of(cfg))


__all__ = ["file_question", "question_text"]
