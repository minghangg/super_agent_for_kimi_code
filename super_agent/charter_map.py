"""The session-name → charter-leaf table: one built-in floor, one merge rule.

Why this module exists (#81 里程碑 1)
------------------------------------
The table and its merge rule lived in ``agent_config`` next to the private-file
loader. They are pure data plus one pure function -- no file is read, no layer
is consulted -- so they belong beside neither the loader nor the charters
themselves (``charters.py`` loads the files). Keeping them there is what made
``agent_config`` too big to add the workbench root to.

The move is the whole point and changes nothing else: ``agent_config`` imports
these names and re-exports them, so ``agent_config.charter_map()`` and
``agent_config.DEFAULT_CHARTER_MAP`` keep working for every caller.

A prefix rule is a **general** fact -- ``wk-`` is a worker, and a worker reads
``worker.md`` -- so the floor ships in the package and a deployment only adds
what is private to it.
"""
from __future__ import annotations

#: Built-in session-name prefix → charter file (ISS-95).
#:
#: Deliberately absent: any entry naming a private project (the old
#: ``pm-<workbench-name>`` line). ``("pm-", "pm.md")`` covers it, and a private
#: project name has no business in an open repository.
DEFAULT_CHARTER_MAP: tuple[tuple[str, str], ...] = (
    ("supervisor", "supervisor.md"),
    ("planner", "planner.md"),
    ("analyst", "analyst.md"),
    ("reviewer", "reviewer.md"),
    ("auditor", "auditor.md"),
    # ``("steward", "steward.md")`` removed 2026-11-28 (user order): the role is
    # retired, and its charter is kept as a non-loaded archive. A key written as
    # ``steward-*`` no longer resolves to any charter, so a dispatch to one fails
    # loudly at warm-up instead of loading a document nothing maintains.
    ("scout", "scout.md"),
    ("worker", "worker.md"),
    ("at-", "analyst.md"),
    ("at", "analyst.md"),
    ("qa", "qa.md"),
    ("pm-", "pm.md"),
    ("pm", "pm.md"),
    ("wk", "worker.md"),
)


def prefixes_hint(pairs) -> str:
    """``；可用前缀：a, b`` for these pairs; ``""`` when there are none.

    A refusal that only says "no charter for that name" makes the reader guess
    the naming scheme, and a guessed name reads like a configuration fault.
    """
    names = sorted({str(p).strip() for p, _ in pairs or () if str(p).strip()})
    return "；可用前缀：" + ", ".join(names) if names else ""


def merge(configured) -> tuple[tuple[str, str], ...]:
    """``(prefix, leaf)`` pairs, longest prefix first.

    The built-in table is a **floor, not a default to be replaced**: a fresh
    clone that configured nothing must still get its charters. A configured
    table is merged **in front** so a deployment can override a prefix or add
    one, without restating the whole table. Before ISS-95 only the configured
    table was returned -- empty in every deployment, so ``charter_for()``
    answered "" for every name and warm-up injected nothing.

    ``configured`` is passed in rather than read here: this function owns the
    merge rule, and the loader owns "which layer answered".
    """
    merged: list[tuple[str, str]] = []
    if isinstance(configured, dict):
        merged.extend((str(k).lower(), str(v)) for k, v in configured.items()
                      if str(v).strip())
    seen = {k for k, _ in merged}
    merged.extend((k, v) for k, v in DEFAULT_CHARTER_MAP if k not in seen)
    # Longest prefix first: ``pm-<project>`` must win over ``pm``.
    merged.sort(key=lambda kv: len(kv[0]), reverse=True)
    return tuple(merged)


__all__ = ["DEFAULT_CHARTER_MAP", "merge"]
