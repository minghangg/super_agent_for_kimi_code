"""The gate a requirement must pass before it can be approved (#181 边改边打扫).

Why a module
------------
``requirement_cli`` is over the 300-line target (310 logic lines). #181 had to
change it (the question link moved out), so it also had to get shorter, and this
is the part that belongs elsewhere: seven checks that decide whether an approval
may proceed. They are a rule about requirements, not about the command line — a
second caller (a supervisor tool, a test) asks the same question, and the checks
were only ever inline because they were written once.

**The projection read here is the persisted one, never a rebuild.** A rebuild from
a truncated read looks identical to a rebuild from a complete one, and the point
of ``require_history_complete`` is to remember which read produced the package.
"""
from __future__ import annotations

from . import requirements as req


def precheck(*, stored: dict, projection: dict, requirement_id: str,
             revision: int | None = None, digest: str | None = None) -> dict:
    """The package an approval may bind, or :class:`RequirementError`.

    ``stored`` is :func:`super_agent.requirements.load_projection` over the state
    root (the persisted document); ``projection`` is the refreshed view the
    revision and hash are read from. They are two arguments because they answer
    two different questions, and one of them must not be recomputed.
    """
    req.require_history_complete(stored, requirement_id)
    package = req.current(projection, requirement_id)
    if package is None:
        raise req.RequirementError("no readable requirement package")
    if package.get("status") != "ready":
        raise req.RequirementError(
            f"requirement status is {package.get('status')}, not ready")
    if revision and package.get("revision") != revision:
        raise req.RequirementError("the current revision differs from --revision")
    if digest and package.get("requirement_hash") != digest:
        raise req.RequirementError("the current hash differs from --hash")
    return package


def approval_of(package: dict) -> dict:
    """The approval document an approved package binds: id, revision, hash, ref."""
    return {"requirement_id": package["requirement_id"],
            "revision": package["revision"],
            "requirement_hash": package["requirement_hash"],
            "package_ref": package["source_ref"],
            "approved_at": req.now()}


__all__ = ["approval_of", "precheck"]
