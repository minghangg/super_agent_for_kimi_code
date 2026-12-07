"""Windows child-process spawn options: hide the console window.

Without ``STARTF_USESHOWWINDOW`` + ``CREATE_NO_WINDOW`` every probe that shells
out (``tasklist``, ``wmic``, ``powershell``) flashes a console window. The shape
of this dict is asserted through ``engine_parts.probes``, which forwards here.

Why the missing-attribute branch exists (#211 r5): this module is one half of a
split, and the *other* half is the one that can run here. ``subprocess`` ships
``STARTUPINFO`` / ``STARTF_USESHOWWINDOW`` / ``CREATE_NO_WINDOW`` only on
Windows, so importing this tree on POSIX and calling ``quiet_kwargs()`` used to
raise ``AttributeError`` - which made the whole Windows tree unimportable in
practice, and took the platform-independent half of it (``wmic`` output parsing,
CIM whitespace collapsing, the ``tasklist`` third answer) out of reach of a Linux
run. Those are string logic; they have nothing to do with which OS runs them.

Returning ``{}`` there is the correct answer to the question this function asks,
not a fallback: POSIX has no console window, so there is nothing to hide - the
same value Windows itself answers when there is no console. The Windows path is
byte-for-byte what it was.
"""
from __future__ import annotations

import subprocess


def quiet_kwargs() -> dict:
    """Hide the console window a child process would otherwise flash.

    Empty where the OS has no such window (POSIX), which is also what Windows
    answers when it has no console to hide.
    """
    startup_cls = getattr(subprocess, "STARTUPINFO", None)
    if startup_cls is None:
        # POSIX: ``subprocess`` has no STARTUPINFO here, and no console window
        # for one to describe. The name is absent, not broken.
        return {}
    startup = startup_cls()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startup}


__all__ = ["quiet_kwargs"]
