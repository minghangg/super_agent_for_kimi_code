"""The archive facade: ``archive_scan`` / ``archive_apply`` as one entry (§3, 2b-2).

Why this module exists
---------------------
§3 of the redesign keeps every operation in **one** service layer so a page and a
command cannot disagree, and 2a/2b-1 both showed the cost of putting a second
subject in that facade file. So the service delegates here and re-exports the two
names: callers keep one import, and the file that grows per archive feature is
this one.

What lives here is the part that is about the **call** rather than about the
work: resolving the workbench root the way every other command does (argument,
then ``$SAFKC_WORKBENCH``, then evidence-only inference) and refusing a call
that names no plan. The scan itself is :mod:`workbench_archive_scan` and the
writer is :mod:`workbench_archive_apply`.
"""
from __future__ import annotations

from . import (
    workbench_archive_apply,
    workbench_archive_scan,
    workbench_root,
)
from .workbench_result import result


def archive_scan(kind, *, root=None, source=None, env=None) -> dict:
    """List archive candidates for ``kind``; reads only.

    Root resolution is ``inspect``'s rule, and its refusal is the same one: a
    scan of an unresolved root would list this checkout's files under a name that
    claims it is a deployment.
    """
    try:
        resolved, _source = workbench_root.resolve_root(root, env=env)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("archive_scan", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_archive_scan.scan(kind, root=resolved, source=source)


def archive_apply(plan) -> dict:
    """Archive what a scan listed; see :mod:`workbench_archive_apply`.

    Both accepted shapes are resolved in the writer (whole result or plan dict),
    because the service has nothing to add to that decision and a second resolver
    here would be the "two answers" failure §3 exists to prevent.
    """
    return workbench_archive_apply.apply(plan)


__all__ = ["archive_apply", "archive_scan"]
