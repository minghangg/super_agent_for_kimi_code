"""The backup facade: ``backup_create`` / ``backup_verify`` as one entry.

Why this module exists (里程碑 2a, 重设计 cid 7046538907 §3)
-----------------------------------------------------------
The重设计 puts ``backup_create``/``backup_verify`` in **one** service layer that
the CLI and (milestone 3) the page both call, so a page cannot save what a
command would refuse. Keeping them inside :mod:`super_agent.workbench_service`
pushed that file to 295 of its 300 lines with three subjects in it (inspect,
init, backup), which is the growth pattern §3.1 exists to stop.

So the service delegates here and re-exports the two names: callers keep one
import, and the file that grows with each new backup feature is this one.
Selection, writing and verification stay in their own modules — this file only
resolves the root and enforces "a package path is required".
"""
from __future__ import annotations

from . import (
    workbench_backup_create,
    workbench_backup_prune,
    workbench_backup_verify,
    workbench_root,
)
from .workbench_result import result


def backup_create(root=None, *, out=None, mode: str = "auto", env=None) -> dict:
    """Snapshot a workbench; the writer is :mod:`workbench_backup_create`.

    ``root`` follows ``inspect``'s rule — an argument, then ``$SAFKC_WORKBENCH``,
    then the evidence-only inference — and a missing root is the same refusal:
    the alternative is a package of this checkout under a name that claims it is
    a deployment.
    """
    try:
        resolved, _source = workbench_root.resolve_root(root, env=env)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("backup_create", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_backup_create.create(resolved, out=out, mode=mode)


def backup_verify(path) -> dict:
    """Check one package; the verifier is :mod:`workbench_backup_verify`.

    No root is involved on purpose: a package is verified where it will be
    restored, which is by definition not the machine that wrote it.
    """
    if not str(path or "").strip():
        return result("backup_verify", ok=False, code="package_required",
                      errors=["backup_verify 需要一个包目录：--package <path>"])
    return workbench_backup_verify.verify(path)


def backup_plan(root=None) -> dict:
    """List the packages over the size cap (#161); see ``workbench_backup_prune``."""
    try:
        resolved, _source = workbench_root.resolve_root(root)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("backup_prune", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_backup_prune.plan(root=resolved)


def backup_prune(root=None, *, names=None, confirm: bool = False) -> dict:
    """Delete the named over-cap packages; see ``workbench_backup_prune``."""
    try:
        resolved, _source = workbench_root.resolve_root(root)
    except workbench_root.WorkbenchRootMissing as exc:
        return result("backup_prune", ok=False, code="root_missing",
                      errors=[str(exc)])
    return workbench_backup_prune.prune(root=resolved, names=names, confirm=confirm)


__all__ = ["backup_create", "backup_plan", "backup_prune", "backup_verify"]
