"""Which manifest entries are members of the package (#81 2a, QA P0 7246921728).

Why this module exists
----------------------
A ``manifest.json`` is a document an attacker can edit. If ``verify`` joins its
``path`` to ``<pkg>/files`` without asking where that lands, an entry of
``../../../outside.txt`` resolves **outside the package**, and a hash that
matches that file makes the verifier say "verified" — QA reproduced exactly
that, ``checked=2, errors=[]``, on a package whose payload never held the file.

That is not a theoretical annoyance: 2b's ``migration_apply`` reads the manifest
to decide what to write, so a traversal entry becomes a write outside the target
root. The check therefore has to be one thing both halves call, and it has to
answer about the *entry*, not merely about the joined path:

* a **relative**, non-empty path whose normalised form stays inside the payload;
* no absolute path, no drive letter, no leading ``/`` or ``\\``;
* no ``..`` segment at all — refusing the segment is stricter than resolving it
  and comparing, and it also rejects ``a/../../b`` which resolves inside but
  reads as an escape attempt.

Windows and POSIX are both handled by inspecting the text rather than the
resolved ``Path``: on POSIX a value like ``C:/x`` is a legal relative name, and a
check that only used ``resolve()`` would accept it here and fail after a move to
Windows.
"""
from __future__ import annotations

import re

#: A drive-letter prefix (``C:``, ``d:``). Rejected rather than normalised: the
#: value would mean different things on the two platforms a package may travel.
_DRIVE = re.compile(r"^[A-Za-z]:")

#: Every separator a manifest may carry. A package written on Windows must be
#: verified on POSIX and the other way round.
_SEPARATORS = re.compile(r"[\\/]")


def normalize(rel) -> str:
    """``rel`` as a ``/``-joined path with surrounding space removed."""
    return _SEPARATORS.sub("/", str(rel or "").strip())


def is_absolute(rel) -> bool:
    """True when ``rel`` names a place from a filesystem root.

    One definition, two callers (里程碑 2b-1): :func:`escape_reason` refuses an
    absolute entry, and ``workbench_migration_paths`` has to *recognise* one to
    rewrite it. Asking the same question with two regexes is how the verifier and
    the migrator start disagreeing about a path they both call "absolute".
    """
    text = str(rel or "").strip()
    return bool(_DRIVE.match(text)) or text.startswith(("/", "\\"))


def escape_reason(rel) -> str:
    """Why ``rel`` is not a package member; ``""`` when it is.

    The message is short because it is embedded in a verify error that already
    names the entry: what the operator needs is the rule, not the lecture.
    """
    text = str(rel or "").strip()
    if not text:
        return "路径为空"
    if _DRIVE.match(text):
        return "是绝对路径（盘符）"
    if text.startswith(("/", "\\")):
        return "是绝对路径"
    parts = _SEPARATORS.split(text)
    if any(part == ".." for part in parts):
        return "含 .. 段，越出包目录"
    if normalize(text) != normalize(text).lstrip("/"):
        return "是绝对路径"
    return ""


__all__ = ["escape_reason", "is_absolute", "normalize"]
