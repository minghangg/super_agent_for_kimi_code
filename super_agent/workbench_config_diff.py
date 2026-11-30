"""What a config edit changes, expressed as rows a person can read (#151).

Why this module exists
----------------------
A preview's whole value is the diff: "改完会变成什么样" is the question the user
ruling made a hard criterion (判据 1), and it is answered for **JSON documents**
— which is what every config file here is. Two callers need it: the write
service (which puts it in the preview body) and the page (which renders it as a
table). One implementation, so the table cannot disagree with the JSON.

The diff is over whole values, not text lines. A line diff of a re-serialised
JSON file reports every line as changed when one key moved, which reads as "the
whole document was rewritten" and makes an operator stop trusting previews.

Paths are dotted (``projects.acme.mode``) and arrays are compared as values: a
list of issues is one field, because "issue 12 was added" is not a change a
config edit is asked to make piecemeal — the operator replaces the list.
"""
from __future__ import annotations

import json

#: One row's kind. ``added``/``removed``/``changed`` are the three a reader acts
#: on; ``unchanged`` is never emitted (a diff that prints everything is not a
#: diff).
ADDED = "added"
REMOVED = "removed"
CHANGED = "changed"


def flatten(value, prefix: str = "") -> dict:
    """``dotted path -> leaf`` for every leaf in ``value``.

    An empty mapping or list is a leaf: "the section was emptied" is a change
    worth reporting, and recursing into it would report nothing at all.
    """
    if isinstance(value, dict) and value:
        out: dict = {}
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(flatten(child, path))
        return out
    if isinstance(value, list):
        return {prefix: value}
    return {prefix: value}


def between(old, new) -> list[dict]:
    """The changed rows between two JSON documents, sorted by path.

    Each row is ``{path, kind, before, after}``; the absent side of an
    added/removed row is ``None``.

    An **empty container** is flattened as a leaf (see :func:`flatten`) so
    "the section was emptied" is reportable — but it must not also be reported as
    a removal when the other side merely filled it. ``projects: {}`` becoming
    ``projects: {acme: …}`` is one addition, not "``projects`` removed, nine keys
    added", so a leaf whose path is the parent of keys on the other side is
    dropped.
    """
    before, after = flatten(old or {}), flatten(new or {})
    rows: list[dict] = []
    for path in sorted(set(before) | set(after)):
        here, there = path in before, path in after
        if here and there:
            if _same(before[path], after[path]):
                continue
            rows.append(_row(path, CHANGED, before[path], after[path]))
        elif here:
            if not _has_child(after, path):
                rows.append(_row(path, REMOVED, before[path], None))
        elif not _has_child(before, path):
            rows.append(_row(path, ADDED, None, after[path]))
    return rows


def _has_child(paths: dict, parent: str) -> bool:
    """True when some path in ``paths`` sits **below** ``parent``."""
    prefix = parent + "."
    return any(path.startswith(prefix) for path in paths)


def _row(path: str, kind: str, before, after) -> dict:
    return {"path": path, "kind": kind, "before": before, "after": after}


def _same(one, other) -> bool:
    """Structural equality for JSON values (``1`` and ``True`` differ)."""
    return json.dumps(one, sort_keys=True, ensure_ascii=False) == \
        json.dumps(other, sort_keys=True, ensure_ascii=False)


def render_value(value) -> str:
    """One leaf as a person reads it. Never used for storage."""
    if value is None:
        return "（无）"
    if isinstance(value, str):
        return value if value else "（空串）"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(render_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def describe(rows: list[dict]) -> str:
    """A one-line summary: ``+3 -1 ~2``. Empty when nothing changes."""
    if not rows:
        return ""
    counts = {ADDED: 0, REMOVED: 0, CHANGED: 0}
    for row in rows:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    return " ".join(f"{word}{counts[kind]}"
                    for word, kind in (("+", ADDED), ("-", REMOVED), ("~", CHANGED))
                    if counts.get(kind))


__all__ = ["ADDED", "CHANGED", "REMOVED", "between", "describe", "flatten",
           "render_value"]
