"""Child-process spawn options: hide the Windows console, do nothing elsewhere.

``engine_parts/probes`` grew this helper for ``git``; #201 found the same
STARTUPINFO block needed by every probe that shells out (``tasklist``,
``wmic``, ``powershell``). One definition here means a POSIX run never has to
reason about ``STARTF_USESHOWWINDOW``, and Windows keeps exactly the behaviour
it had.

``probes.quiet_subprocess_kwargs`` keeps its name and forwards here, because
``tests/test_startup_health.py:273`` asserts on the helper *through* ``probes``
and patches ``probes._CODE_VERSION`` alongside it.
"""
from __future__ import annotations

import subprocess

from .detect import is_windows


def quiet_kwargs() -> dict:
    """Hide the console window a child process would otherwise flash on Windows.

    Empty on POSIX, where there is no console to hide.
    """
    if not is_windows():
        return {}
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startup}


__all__ = ["quiet_kwargs"]
