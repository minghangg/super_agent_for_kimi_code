"""JSON values rendered as one line of prose (#153 F2/F3).

Why this module exists
----------------------
Both audit views put a log row into a table cell, and a log row's values are not
all strings: ``thread`` is a string, ``requirement_id`` is null, ``consumers`` is
a list, ``conditions`` is a nested object. Two private copies of this rendering
were written first, one per view, and they had already drifted — the audit copy
carried an extra ``None`` guard the events copy did not (QA 7292045188 P1-3).

It is a module rather than a helper in ``workbench_ui_page`` because it renders
**data**, not markup: its output is inserted into a cell that the page module then
escapes, and putting it beside the HTML helpers would invite someone to inline
unescaped HTML here.

The one rule that matters: ``None`` and the empty string both render as ``""``,
so a missing field leaves a gap in a ``k=v`` list instead of the word ``None``
inside a table about a real deployment.
"""
from __future__ import annotations


def flatten(value) -> str:
    """``value`` as text; lists and dicts recurse so no row is truncated."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(flatten(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {flatten(item)}"
                               for key, item in value.items()) + "}"
    return str(value)


__all__ = ["flatten"]
