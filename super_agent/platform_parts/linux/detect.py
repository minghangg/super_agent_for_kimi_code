"""POSIX: the platform answer is a constant, not a question.

The mirror of the Windows module: no branch, no question, only the answer this
directory stands for. ``platform_name`` keeps saying ``"posix"`` rather than
``"linux"`` because that is the tag callers and logs have always seen, and the
split is not the place to rename a value that appears in records.
"""
from __future__ import annotations


def is_windows() -> bool:
    """False: this package is only importable as the POSIX implementation."""
    return False


def platform_name() -> str:
    """``"posix"`` - a readable tag for logs and records."""
    return "posix"


__all__ = ["is_windows", "platform_name"]
