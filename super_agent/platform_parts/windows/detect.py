"""Windows: the platform answer is a constant, not a question.

Nothing here asks what platform this is - it *is* the Windows answer. That is
the whole point of the split: a reader changing Windows behaviour never has to
read the POSIX branch, because there is no branch on this side.

The name ``is_windows`` is kept because callers outside the package ask
``platform_parts.is_windows()`` and must not be edited; inside the package the
value is already decided by which directory was imported.
"""
from __future__ import annotations


def is_windows() -> bool:
    """True: this package is only importable as the Windows implementation."""
    return True


def platform_name() -> str:
    """``"windows"`` - a readable tag for logs and records."""
    return "windows"


__all__ = ["is_windows", "platform_name"]
