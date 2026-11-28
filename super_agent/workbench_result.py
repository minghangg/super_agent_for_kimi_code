"""The one answer shape every workbench service call returns (#81 重设计 §3).

Why this module exists (里程碑 2a)
---------------------------------
里程碑 1 kept this factory private inside :mod:`super_agent.workbench_service`.
Backup needs the same shape, and ``workbench_service`` imports ``workbench_backup``
to forward the call, so the backup module cannot import the service back — that
is a cycle. The factory therefore lives in its own module and both sides import
it: one definition, two callers, which is the threshold §3.2 asks for.

The keys are a contract, not a convention. A UI or a script reads ``ok`` first
and then names the outcome in ``code``; ``operation_id`` is what ties a package
on disk to the run that wrote it; ``evidence`` holds numbers (counts, bytes,
hashes) and never a credential value; ``errors`` and ``warnings`` are separate
because one means "did not happen" and the other means "happened, but look".
"""
from __future__ import annotations

import uuid

#: Every key a caller may rely on, in the order a reviewer reads them.
KEYS = ("ok", "code", "operation", "operation_id", "evidence", "errors",
        "warnings")

#: Twelve hex characters: long enough that two runs never collide, short enough
#: to name a package directory and still read it back in a comment.
ID_CHARS = 12


def new_id() -> str:
    """A fresh operation id. Exposed so a writer can name its artifact before
    it has a result to attach the id to (the package directory)."""
    return uuid.uuid4().hex[:ID_CHARS]


def result(operation: str, *, ok: bool = True, code: str = "ok",
           evidence=None, errors=None, warnings=None,
           operation_id: str = "") -> dict:
    """One answer, in the one shape every caller may rely on.

    ``operation_id`` is injectable so a writer can stamp the same id into the
    artifact it produces: a ``manifest.json`` carrying an id no result ever
    named cannot be traced back to the run that wrote it.
    """
    return {"ok": bool(ok), "code": code, "operation": operation,
            "operation_id": operation_id or uuid.uuid4().hex[:12],
            "evidence": evidence or {}, "errors": list(errors or []),
            "warnings": list(warnings or [])}


__all__ = ["KEYS", "result"]
