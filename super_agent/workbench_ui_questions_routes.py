"""The two questionnaire routes as the handler calls them (#181).

Why this module
---------------
Both halves of the answer route need things only a live request has: the GET page
computes its CSRF value from **this** request's credential, and the POST compares
the submitted value against the same derivation. That is dispatch, not rendering
and not storage, so it does not belong in the page module (pure markup) or the
store (no HTTP).

``workbench_ui_serve`` was at its 300-line target before #181; putting the two
handlers there would have taken it to 350 for two branches. They live here and the
handler keeps a call each — the same split ``workbench_ui_paths`` made for the
shape checks.
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_ui_csrf as csrf_mod
from . import workbench_ui_question_page as page_mod
from . import workbench_ui_questions_write as write_mod


def render(handler, gate, insp: dict, qid: str) -> tuple[int, str]:
    """``GET /questions/<qid>``: ``(status, html)``.

    404 for an id no file answers, 410 for a question the current requirement
    revision superseded — the same statuses the standalone page answers, so a
    reader moving between the two surfaces is told the same thing.
    """
    view = page_mod.one_view(
        insp, qid, csrf=csrf_mod.value(gate, handler))
    if view.get("code") == "question_unknown":
        return 404, page_mod.render_one(view)
    return (410 if view.get("state") == "stale" else 200,
            page_mod.render_one(view))


def answer(handler, gate, insp: dict, qid: str, transport) -> tuple[int, str]:
    """``POST /questions/<qid>``: ``(status, html)``; raises FormError on refusal."""
    return write_mod.dispatch(handler, gate, insp, qid, transport)


def known(insp: dict) -> bool:
    """Whether the inspection resolved a root the store can be read from.

    Kept here rather than repeated in the two callers: an inspection that failed
    has no ``evidence``, and asking the store anyway would raise ``KeyError``
    where the page should say "this deployment cannot be read".
    """
    return bool(insp.get("ok") and Path(str((insp.get("evidence") or {}).get("root") or "")))


__all__ = ["answer", "known", "render"]
