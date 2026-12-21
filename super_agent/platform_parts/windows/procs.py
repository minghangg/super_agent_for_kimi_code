"""Windows liveness and command-line probes: ``OpenProcess`` first, ``tasklist`` second.

No branch lives here: this module *is* the Windows path. ``process_state`` asks
``OpenProcess`` because it spawns nothing, and only falls back to ``tasklist``
when a stripped ctypes cannot even open ``kernel32``.

There is deliberately **no ``kill_alive``** on this side. Its implementation is
``os.kill(pid, 0)``, and CPython documents that on Windows a non-console signal
reaches ``TerminateProcess`` - asking "is this alive" would kill it. Keeping the
name out of this package is the point of the split, not an oversight.

``proc_cmdline`` answers ``None`` here: Windows has no ``/proc``, and ``None``
means "this probe cannot ask", which is a different answer from ``""``
("the command line is empty").
"""
from __future__ import annotations

import subprocess

from .subproc import quiet_kwargs

#: ``ERROR_ACCESS_DENIED``: the pid exists, this account may not query it.
_ERROR_ACCESS_DENIED = 5

#: ``ERROR_INVALID_PARAMETER``: the pid is provably gone.
_ERROR_INVALID_PARAMETER = 87

#: ``STILL_ACTIVE``: the only exit code that means "a live process", not a
#: leftover object a handle can still open.
_STILL_ACTIVE = 259


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    """Run a probe, answering ``None`` when the probe itself could not run."""
    try:
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, check=False,
                              **quiet_kwargs())
    except (OSError, subprocess.SubprocessError):
        return None


def openprocess_alive(pid: int) -> bool | None:
    """``OpenProcess`` + ``GetExitCodeProcess`` - no child process, so cheapest.

    **A refused handle is not a dead pid.** ``OpenProcess`` fails with
    ``ERROR_ACCESS_DENIED`` when the process exists but belongs to another
    account or is a protected system process - ``tasklist`` lists those (pid 4
    among them). Only ``ERROR_INVALID_PARAMETER`` proves the pid is gone.
    Collapsing the two read 136 of 518 live pids on this machine as dead, which
    let ``pidlock.is_stale`` take over a running engine's lock (QA P0, #201).

    Answers ``None`` when ctypes could not ask at all (a stripped build), which
    lets the caller fall back to ``tasklist``.
    """
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_INVALID_PARAMETER:
                return False
            if error == _ERROR_ACCESS_DENIED:
                # It exists; this account may not query it.
                return True
            return None
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError):
        return None


def tasklist_alive(pid: int) -> bool | None:
    """``tasklist`` liveness - the probe that needs no ctypes and no PowerShell.

    Returns ``None`` when the probe itself could not run. Answering ``False``
    there would say "provably gone" about a question that was never asked, and
    this is the fallback ``process_state`` reaches *because* the cheaper probe
    already said "cannot tell" (QA P1, #201).
    """
    done = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], 10)
    if done is None:
        return None
    out = (done.stdout or "").strip()
    return bool(out) and "no tasks" not in out.lower() and str(pid) in out


def process_state(pid: int) -> bool | None:
    """``True`` alive / ``False`` gone / ``None`` the probe could not tell.

    ``OpenProcess`` is asked first because it spawns nothing; only a ctypes that
    cannot even open ``kernel32`` falls back to ``tasklist``.
    """
    from .._common import coerce_pid

    target = coerce_pid(pid)
    if target is None:
        return False
    state = openprocess_alive(target)
    if state is not None:
        return state
    return tasklist_alive(target)


def process_alive(pid: int) -> bool:
    """Best-effort liveness that never signals the target.

    ``None`` (could not tell) collapses to ``False`` here because the callers of
    *this* name act on "gone": they start a fresh holder. A caller that must not
    make that leap asks :func:`process_state` instead.
    """
    return process_state(pid) is True


def wmic_cmdline(pid: int) -> str | None:
    """``wmic`` probe. Absent on recent Windows builds, so this may return None."""
    done = _run(["wmic", "process", "where", f"ProcessId={int(pid)}",
                 "get", "CommandLine", "/value"], 10)
    if done is None:
        return None
    for line in (done.stdout or "").splitlines():
        if line.startswith("CommandLine="):
            return line.split("=", 1)[1].strip() or None
    return None


def cim_cmdline(pid: int) -> str | None:
    """``Get-CimInstance`` fallback: the probe that still works without wmic."""
    script = (f"Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' "
              "| Select-Object -ExpandProperty CommandLine")
    done = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 script], 20)
    if done is None:
        return None
    return " ".join((done.stdout or "").split()) or None


def proc_cmdline(pid: int) -> str | None:
    """``None``: Windows has no ``/proc``, so this probe cannot ask.

    ``None`` rather than ``""`` on purpose - "could not read the command line"
    and "the command line is empty" are different facts (``fail_loud.md`` §三),
    and every Windows caller reaches :func:`cim_cmdline` instead.
    """
    return None


def terminate_tree(pid: int) -> tuple[bool, str]:
    """Force-stop ``pid`` **and its own children**: ``taskkill /PID /T /F``.

    ``/T`` walks the children of *this* pid and nothing else, which is why it is
    the only cleanup shape this module offers: matching a process *name* would
    reach an unrelated project's process. ``/F`` is deliberate here - the
    graceful path is :func:`signal_pid` (one ``CTRL_BREAK_EVENT``), and this
    function is reached only after that budget expired.

    ``(handled, state)``: ``(True, "taskkill")`` when the command reported
    success, ``(False, reason)`` otherwise. A process already gone makes
    ``taskkill`` exit non-zero; the caller treats that as its own answer.
    """
    done = _run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], 20)
    if done is None:
        return False, "taskkill 无法运行"
    if done.returncode == 0:
        return True, "taskkill"
    detail = (done.stderr or done.stdout or "").strip()[:200]
    return False, f"taskkill rc={done.returncode}: {detail}"



def __getattr__(name: str):
    """Name the tree a probe belongs to instead of a bare ``AttributeError``.

    The rest of the platform layer is split across two trees, so half the probe
    names are absent here on purpose. ``_foreign`` explains which one owns the
    name; anything else keeps Python's default behaviour.
    """
    from .._foreign import foreign_probe_error

    error = foreign_probe_error("windows", name)
    if error is not None:
        raise error
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "cim_cmdline",
    "openprocess_alive",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "tasklist_alive",
    "terminate_tree",
    "wmic_cmdline",
]
