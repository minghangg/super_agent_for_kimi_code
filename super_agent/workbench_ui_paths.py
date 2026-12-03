"""The two path-shaped routes: shape check here, lookup in the handler.

Why this module exists (#150 批 1, 拆自 ``workbench_ui_serve``)
-------------------------------------------------------------
``serve.py`` owns the HTTP surface, and the two pattern routes it keeps were each
a copy of the same four-line name check: split on ``/``, compare the shape, then
reject an empty name, a dotted name, or one carrying a separator. Two copies of
one check is how a hardening fix reaches one route and not the other.

**What this module does not do: resolve anything.** A name that passes the shape
check is still only a *candidate* — the caller looks it up in the allowlist's
project table, or in the package listing, and answers 404 when it is absent.
That is why these are here and not registry rows: the registry answers "is this
exact path a page", this answers "what name is a pattern route carrying".
"""
from __future__ import annotations

from urllib.parse import unquote

#: The pattern routes this service owns, as the 404 body spells them.
PATTERNS = {"/projects": "/projects/<项目短名>",
            "/questions": "/questions/<问卷 id>"}
TAIL = ("/api/backups/<包名>/verify.json",)


def _shape_ok(name: str) -> bool:
    """Whether ``name`` can be a lookup key at all.

    Empty, ``.``/``..``, a leading dot, or any separator: none of those can be a
    project short name or a package name, and passing one to a lookup would be
    asking a question with a forged key. The check is deliberately about *shape*
    only -- whether the key exists is the caller's answer to give.
    """
    if not name or name in (".", "..") or name.startswith("."):
        return False
    return not any(bad in name for bad in ("/", "\\", ":"))


def project_name(path: str) -> str | None:
    """``/projects/<name>`` -> ``<name>``; ``None`` for anything else."""
    parts = [part for part in path.split("/") if part]
    if len(parts) != 2 or parts[0] != "projects":
        return None
    name = unquote(parts[1])
    return name if _shape_ok(name) else None


def question_id(path: str) -> str | None:
    """``/questions/<qid>`` -> ``<qid>``; ``None`` for anything else.

    Same shape rule as the two below: one segment, decoded here, refused before
    it can become a file name. The id is a hex prefix (``at_store`` mints it),
    so the check is also what keeps ``/questions/../../config`` from reaching the
    store at all.
    """
    parts = [part for part in path.split("/") if part]
    if len(parts) != 2 or parts[0] != "questions":
        return None
    name = unquote(parts[1])
    return name if _shape_ok(name) else None


def verify_name(path: str) -> str | None:
    """``/api/backups/<name>/verify.json`` -> ``<name>``; ``None`` otherwise.

    The segment arrives URL-encoded, so it is decoded **here** and then checked
    by shape: refusing it at this boundary means :func:`verify_package` never
    sees a path-shaped argument, and the answer is a plain 404 rather than a
    lookup that happens to miss.
    """
    parts = [part for part in path.split("/") if part]
    if len(parts) != 4 or parts[0] != "api" or parts[1] != "backups":
        return None
    if parts[3] != "verify.json":
        return None
    name = unquote(parts[2])
    return name if _shape_ok(name) else None


__all__ = ["PATTERNS", "TAIL", "project_name", "question_id", "verify_name"]
