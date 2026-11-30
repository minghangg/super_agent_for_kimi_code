"""One query-string value, read the way the page's own URLs spell it (#152).

Why this module exists
----------------------
Three pages read a question out of the URL: the timeline takes ``?issue=``, the
search takes ``?q=``, and the backlog takes neither. The access token lives in
the same string as ``?t=``, so a view cannot treat the query as "the term" — it
has to pick out its own key.

``parse_qs`` is the stdlib answer and is used here rather than re-implemented:
the first value wins, a repeated key is not a second question, and a blank value
reads as absent (``?issue=`` is "nothing typed", not "search for the empty
string", which would match everything).
"""
from __future__ import annotations

from urllib.parse import parse_qs, quote

#: The page that shows one thread's events.
TIMELINE_PATH = "/timeline"


def value(query: str, name: str) -> str:
    """The first non-blank value of ``name`` in a raw query string, else ``""``."""
    if not query:
        return ""
    found = parse_qs(str(query), keep_blank_values=True).get(name) or []
    for item in found:
        text = str(item).strip()
        if text:
            return text
    return ""


def timeline_href(thread: str) -> str:
    """``/timeline?issue=<thread>`` with the query value **encoded**.

    ``#`` is the fragment delimiter in a URL, so an unencoded ``owner/repo#81``
    turns the link into ``/timeline?issue=owner/repo`` plus a fragment ``81``:
    the browser drops everything after the ``#`` before the request leaves, and
    the page then answers 「既不是单号」. ``html.escape`` does not help — it
    escapes markup characters, not URL syntax.

    ``safe=""`` so ``/`` is encoded too: the value is one parameter, and a
    literal slash inside it would be readable only by accident of the router.
    """
    return f"{TIMELINE_PATH}?issue={quote(str(thread or ''), safe='')}"


def project_href(name: str) -> str:
    """``/projects/<name>`` with the path segment encoded.

    The same class of bug as :func:`timeline_href`: a project name is a path
    segment, so a name carrying ``#`` or ``?`` must arrive encoded or the route
    never sees it.
    """
    return f"/projects/{quote(str(name or ''), safe='')}"


__all__ = ["TIMELINE_PATH", "project_href", "timeline_href", "value"]
