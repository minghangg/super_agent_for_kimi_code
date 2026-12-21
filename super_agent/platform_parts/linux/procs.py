"""POSIX liveness and command-line probes: ``os.kill(pid, 0)`` and ``/proc``.

No branch lives here: this module *is* the POSIX path. Three answers are kept
distinct on purpose:

* ``True``  - the pid is alive;
* ``False`` - the pid is provably gone (``ProcessLookupError``);
* ``None``  - the probe itself failed (any other ``OSError``).

Callers that only want a boolean use :func:`process_alive`; callers that must not
mistake "unknown" for "dead" use :func:`process_state`.

``kill_alive`` lives **only** in this package: ``os.kill(pid, 0)`` delivers a
terminating signal on Windows, so exporting it there would be a loaded gun.
"""
from __future__ import annotations

import os
from pathlib import Path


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
    """``True`` alive / ``False`` gone or a zombie / ``None`` unknown."""
    from .._common import coerce_pid

    target = coerce_pid(pid)
    if target is None:
        return False
    try:
        # A terminated child stays in /proc until its parent reaps it. Signal 0
        # still succeeds for that zombie, so the signal probe alone reports a
        # stopped launcher as alive for ever.
        stat = Path(f"/proc/{target}/stat").read_bytes()
        state = stat.rsplit(b")", 1)[-1].split()
        if state[:1] == [b"Z"]:
            return False
    except OSError:
        pass
    return kill_alive(target)


def process_alive(pid: int) -> bool:
    """Best-effort liveness that never signals the target.

    ``None`` (could not tell) collapses to ``False`` here because the callers of
    *this* name act on "gone": they start a fresh holder. A caller that must not
    make that leap asks :func:`process_state` instead.
    """
    return process_state(pid) is True


def proc_cmdline(pid: int) -> str | None:
    """The POSIX answer: ``/proc/<pid>/cmdline``, NUL-separated.

    ``None`` when ``/proc`` is absent or unreadable - kernels build without it,
    and macOS does not mount it - which is "could not ask", not "empty".
    """
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return None
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip() or None


def terminate_tree(pid: int) -> tuple[bool, str]:
    """**Not implemented on POSIX**: this layer can only signal one pid.

    The only POSIX stop here is a single-pid ``SIGTERM`` (``signal_pid``). Walking
    ``/proc`` children would be a new mechanism with its own races, so this
    answers "unsupported" rather than pretending: a caller must report residual
    children instead of claiming they were cleaned.
    """
    return False, "unsupported: POSIX 平台层只有单 pid SIGTERM，无进程树清理"



def __getattr__(name: str):
    """Name the tree a probe belongs to instead of a bare ``AttributeError``.

    The rest of the platform layer is split across two trees, so half the probe
    names are absent here on purpose. ``_foreign`` explains which one owns the
    name; anything else keeps Python's default behaviour.
    """
    from .._foreign import foreign_probe_error

    error = foreign_probe_error("linux", name)
    if error is not None:
        raise error
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["kill_alive", "proc_cmdline", "process_alive", "process_state",
           "terminate_tree"]
