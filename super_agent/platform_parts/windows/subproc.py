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

import os
import signal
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


__all__ = ["graceful_kwargs", "graceful_signal", "quiet_kwargs", "signal_pid"]


def graceful_kwargs() -> dict:
    """Spawn options that let a parent **gracefully** stop this child later.

    ``CREATE_NEW_PROCESS_GROUP`` gives the child its own console group, so
    ``CTRL_BREAK_EVENT`` reaches only it (and its own children) as ``SIGBREAK``.
    Without it the only available stop is ``TerminateProcess``, which skips every
    ``finally`` in the child -- so a host could never stop a launcher cleanly.

    Not a fallback and not a behaviour change for existing callers: it is a new
    option the bootstrap host asks for explicitly.
    """
    return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}


def _console_break(pid) -> tuple[bool, str]:
    """Raise ``CTRL_BREAK_EVENT`` on *pid*'s console group; ``(sent, why)``.

    ``os.kill`` with a console-event constant is not a hard kill: Windows
    delivers it to the process group *pid* names, and the target's own handler
    (``SIGBREAK``) decides what happens. ``CREATE_NEW_PROCESS_GROUP`` at spawn is
    what scopes it to one group; a pid that never asked for one has no group of
    its own, and the event then reaches whatever group the pid belongs to.

    ``TerminateProcess`` is deliberately not the fallback: it skips every
    ``finally`` in the child, which is the outcome the graceful path exists to
    avoid.
    """
    event = getattr(signal, "CTRL_BREAK_EVENT", None)
    if event is None or not hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        return False, "CTRL_BREAK_EVENT/CREATE_NEW_PROCESS_GROUP 不可用"
    try:
        os.kill(int(pid), event)
    except SystemError as exc:
        # CPython 3.10 on Windows can raise SystemError after the console event
        # was delivered; report it as sent and let the caller's wait/deadline
        # decide whether the process actually stopped.
        return True, f"CTRL_BREAK_EVENT (SystemError: {exc})"
    except (OSError, ValueError, TypeError) as exc:
        return False, f"CTRL_BREAK_EVENT 投递失败：{type(exc).__name__}: {exc}"
    return True, "CTRL_BREAK_EVENT"


def graceful_signal(proc) -> tuple[bool, str]:
    """Deliver ``CTRL_BREAK_EVENT`` to ``proc``'s group; ``(sent, description)``.

    ``Popen.send_signal`` refuses ``SIGBREAK`` on Windows (``ValueError:
    Unsupported signal``), so the console event is raised directly on the pid the
    handle owns. ``CREATE_NEW_PROCESS_GROUP`` scopes it to that group, which is
    why this cannot reach the parent or another directory's launcher.
    """
    return _console_break(proc.pid)


def signal_pid(pid: int) -> tuple[bool, str]:
    """Deliver ``CTRL_BREAK_EVENT`` to *pid*'s group; ``(sent, description)``.

    Same channel as :func:`graceful_signal`, for a caller holding only a pid. The
    group scoping comes from how the target was spawned (``graceful_kwargs``), so
    a pid from any other source keeps its own group and the event reaches that
    group - which is why a hard kill is not substituted here.
    """
    return _console_break(pid)
