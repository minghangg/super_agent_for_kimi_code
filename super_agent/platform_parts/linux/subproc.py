"""POSIX child-process spawn options: nothing to hide, nothing to add.

There is no console to hide on POSIX, so the answer is an empty dict - the same
value the Windows branch returns only when it has no console either. Keeping the
function means ``_run`` in ``procs`` can call one name on both platforms.
"""
from __future__ import annotations


def quiet_kwargs() -> dict:
    """Empty: POSIX has no console window to hide."""
    return {}


__all__ = ["quiet_kwargs"]
