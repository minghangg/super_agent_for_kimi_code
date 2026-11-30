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

from urllib.parse import parse_qs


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


__all__ = ["value"]
