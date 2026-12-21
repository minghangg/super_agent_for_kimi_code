"""POSIX child-process spawn options: nothing to hide, nothing to add.

There is no console to hide on POSIX, so the answer is an empty dict - the same
value the Windows branch returns only when it has no console either. Keeping the
function means ``_run`` in ``procs`` can call one name on both platforms.

``signal_pid`` is the pid-shaped half of ``graceful_signal``: a caller that holds
only a pid (not a ``Popen``) still asks the platform layer how to stop it
politely. ``os`` and ``signal`` are imported at module level so a test can patch
``linux.subproc.os.kill`` and assert on the signal without touching a process.
"""
from __future__ import annotations

import os
import signal


def quiet_kwargs() -> dict:
    """Empty: POSIX has no console window to hide."""
    return {}


__all__ = ["graceful_kwargs", "graceful_signal", "quiet_kwargs", "signal_pid"]


def graceful_kwargs() -> dict:
    """Spawn options that let a parent **gracefully** stop this child later.

    ``start_new_session`` puts the child in its own process group, so a
    ``SIGTERM`` to it cannot reach the parent's group or another directory's
    launcher. The child's own stop handler then runs and it writes its own
    clean-stop state.
    """
    return {"start_new_session": True}


def graceful_signal(proc) -> tuple[bool, str]:
    """Deliver ``SIGTERM`` to the child's own session; ``(sent, description)``."""
    try:
        proc.terminate()
    except OSError as exc:
        return False, f"SIGTERM 投递失败：{type(exc).__name__}: {exc}"
    return True, "SIGTERM"


def signal_pid(pid: int) -> tuple[bool, str]:
    """Deliver ``SIGTERM`` to *pid*; ``(sent, description)``.

    The pid-shaped twin of :func:`graceful_signal`: same signal, same contract,
    for a caller that has no handle. ``SIGTERM`` rather than ``SIGKILL`` because
    the child's own stop handler must run; a hard kill is not this function's
    decision to make.
    """
    try:
        os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError, TypeError) as exc:
        return False, f"SIGTERM 投递失败：{type(exc).__name__}: {exc}"
    return True, "SIGTERM"
