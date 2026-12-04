"""Process liveness and command-line probes, written once.

Why a module of its own: #201 found **five** separate ``_pid_alive``
implementations (``pidlock``, ``decide_watch``, ``dev_quota``, ``at_cli``,
``wss_bus``) and **three** command-line probes, each with its own idea of what
"cannot tell" means. Four of the five answered "not alive" on *any* exception,
which turns a transient probe failure into "the incumbent is gone" - the silent
wrong answer ``fail_loud.md`` §2.3 forbids. One answer here means one place to
fix, and one place a POSIX branch has to satisfy.

Three answers are kept distinct on purpose:

* ``True``  - the pid is alive;
* ``False`` - the pid is provably gone (``ProcessLookupError``, no such task);
* ``None``  - the probe itself failed (spawn error, timeout).

Callers that only want a boolean use :func:`process_alive`; callers that must
not mistake "unknown" for "dead" use :func:`process_state`.

Only the *building blocks* live here. Which probe to try in which order stays
with the caller whose decision depends on it - ``pidlock`` asks ``wmic`` then
CIM because a missing answer there would clear a live lock - so the order is
visible where it matters instead of hidden behind one global policy.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .detect import is_windows


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    """Run a probe, answering ``None`` when the probe itself could not run."""
    from .subproc import quiet_kwargs

    try:
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, check=False,
                              **quiet_kwargs())
    except (OSError, subprocess.SubprocessError):
        return None


def openprocess_alive(pid: int) -> bool | None:
    """``OpenProcess`` + ``GetExitCodeProcess`` - no child process, so cheapest.

    The exit code matters: a handle can open on a process that has already
    exited, and only ``STILL_ACTIVE`` (259) says the pid is a live one rather
    than a leftover object. Answers ``None`` when ctypes could not ask at all
    (a stripped build), which lets the caller fall back to ``tasklist``.

    **A refused handle is not a dead pid.** ``OpenProcess`` fails with
    ``ERROR_ACCESS_DENIED`` (5) when the process exists but belongs to another
    account or is a protected system process - ``tasklist`` lists those (pid 4
    among them). Only ``ERROR_INVALID_PARAMETER`` (87) proves the pid is gone.
    Collapsing the two read 136 of 518 live pids on this machine as dead, which
    let ``pidlock.is_stale`` take over a running engine's lock (QA P0, #201).
    """
    import ctypes
    from ctypes import wintypes

    _ERROR_ACCESS_DENIED = 5
    _ERROR_INVALID_PARAMETER = 87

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
            return code.value == 259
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


def kill_alive(pid: int) -> bool | None:
    """``os.kill(pid, 0)`` - the POSIX probe. Signal 0 checks, never delivers."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # The pid exists; this process may not signal it.
        return True
    except OSError:
        return None
    return True


def process_state(pid: int) -> bool | None:
    """``True`` alive / ``False`` gone / ``None`` the probe could not tell.

    On Windows ``OpenProcess`` is asked first because it spawns nothing; only a
    ctypes that cannot even open ``kernel32`` falls back to ``tasklist``.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if is_windows():
        state = openprocess_alive(pid)
        if state is not None:
            return state
        return tasklist_alive(pid)
    return kill_alive(pid)


def process_alive(pid: int) -> bool:
    """Best-effort liveness that never signals the target.

    ``None`` (could not tell) collapses to ``False`` here because the callers
    of *this* name act on "gone": they start a fresh holder. A caller that must
    not make that leap asks :func:`process_state` instead.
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
    """The POSIX answer: ``/proc/<pid>/cmdline``, NUL-separated."""
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip() or None
