"""Windows child-process spawn options: hide the console window.

Without ``STARTF_USESHOWWINDOW`` + ``CREATE_NO_WINDOW`` every probe that shells
out (``tasklist``, ``wmic``, ``powershell``) flashes a console window. The shape
of this dict is asserted through ``engine_parts.probes``, which forwards here.
"""
from __future__ import annotations

import subprocess


def quiet_kwargs() -> dict:
    """Hide the console window a child process would otherwise flash."""
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startup}


__all__ = ["quiet_kwargs"]
