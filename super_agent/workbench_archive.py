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

from pathlib import Path

from . import (
    workbench_archive_apply,
    workbench_archive_prune,
    workbench_archive_scan,
    workbench_root,
    workbench_trash,
)
from .workbench_result import result


def archive_scan(kind, *, root=None, source=None, env=None) -> dict:
    """List archive candidates for ``kind``; reads only.

    Root resolution is ``inspect``'s rule, and its refusal is the same one: a
    scan of an unresolved root would list this checkout's files under a name that
    claims it is a deployment.

    For ``kind="artifacts"`` the source is the deployment's configured recycle bin
    (#151 P3): ``paths.trash_root``, or ``<root>/trash`` when nothing is declared.
    An explicit ``source`` still wins — that is the ``--from`` override — and is
    *not* sanctioned, so it must stay inside the root.
    """
    try:
        resolved, _source = workbench_root.resolve_root(root, env=env)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("archive_scan", ok=False, code="root_missing",
                      errors=[str(exc)])
    sanctioned = False
    if source is None and (workbench_archive_scan.KINDS[kind][0] ==
                           workbench_trash.DEFAULT_NAME):
        doc = _document(resolved)
        bin_path, bin_source = workbench_trash.for_document(doc, root=resolved)
        source = str(bin_path)
        sanctioned = bin_source == workbench_trash.SOURCE_CONFIG
    return workbench_archive_scan.scan(kind, root=resolved, source=source,
                                       sanctioned=sanctioned)


def _document(root) -> dict:
    """The private document inside ``root``, or ``{}`` when it cannot be read.

    A document that will not parse is not this call's verdict: ``archive_scan``
    answers "nothing to archive" at the default address, and ``inspect`` is the
    call that refuses a broken file. Reading it here only decides whether the bin
    came from configuration.
    """
    from . import agent_config, workbench_root

    path = Path(root).joinpath(*workbench_root.CONFIG_REL)
    if not path.is_file():
        return {}
    try:
        return agent_config.peek(path)
    except agent_config.AgentConfigError:
        return {}


def archive_apply(plan) -> dict:
    """Archive what a scan listed; see :mod:`workbench_archive_apply`.

    Both accepted shapes are resolved in the writer (whole result or plan dict),
    because the service has nothing to add to that decision and a second resolver
    here would be the "two answers" failure §3 exists to prevent.
    """
    return workbench_archive_apply.apply(plan)


def archive_scan_expired(*, root=None, now=None) -> dict:
    """List expired batches (#161); see :mod:`workbench_archive_prune`.

    Root resolution is ``archive_scan``'s rule and its refusal, for the same
    reason: a listing of this checkout's files under a deployment's name is a
    wrong answer that looks like a right one.
    """
    try:
        resolved, _source = workbench_root.resolve_root(root)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("archive_scan_expired", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_archive_prune.scan(root=resolved, now=now)


def archive_prune(*, root=None, archive_id=None, confirm: bool = False,
                  now=None) -> dict:
    """Delete one expired batch; see :mod:`workbench_archive_prune`."""
    try:
        resolved, _source = workbench_root.resolve_root(root)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("archive_prune", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_archive_prune.prune(root=resolved, archive_id=archive_id,
                                         confirm=confirm, now=now)


__all__ = ["archive_apply", "archive_prune", "archive_scan", "archive_scan_expired"]
