"""Which platform this process is on, asked in exactly one place.

Every other module that used to spell ``os.name == "nt"`` imports from here, so
a future POSIX/macOS branch has one switch to read instead of twenty scattered
comparisons. The check is deliberately ``os.name`` and not ``sys.platform``:
the rest of the repo already decided that way (#201 inventory), and mixing the
two spellings makes ``mock.patch.object(module.os, "name", "nt")`` - the seam
four test suites already use - stop reaching half the call sites.
"""
from __future__ import annotations

import os


def is_windows() -> bool:
    """True on Windows (``nt``), False on every POSIX flavour."""
    return os.name == "nt"


def platform_name() -> str:
    """``"windows"`` or ``"posix"`` - a readable tag for logs and records."""
    return "windows" if is_windows() else "posix"
