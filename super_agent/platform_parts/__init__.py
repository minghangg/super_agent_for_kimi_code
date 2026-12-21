"""``super_agent/platform_parts`` - the one place platform differences live.

#211 split this package in two. Instead of one module per concern carrying an
``if``, there are now two complete implementations and one selector:

```text
platform_parts/
    __init__.py   <- selects windows/ or linux/ on import, then re-exports
    _common.py    <- the part that is identical on both platforms
    windows/      <- complete Windows implementation, no branches
    linux/        <- complete POSIX implementation, no branches
```

Why two trees rather than one with branches: changing Windows behaviour meant
reading the POSIX branch, and a mistake in one side could only be caught by
running the other. With two trees a Windows change is a Windows-only edit, and a
packaging step can ship one directory.

**This module is the only place that asks which platform it is on.** The two
implementation packages contain no ``os.name`` and no ``sys.platform``; each
``detect.py`` answers with a constant, because by the time it is imported the
question has already been settled here.

Behaviour is unchanged: the public names, their signatures and their semantics
are the ones #201/#203 established, because twelve host modules import this
package and none of them is edited by the split.

Platform-only probes stay platform-only (SR ruling on #211, cid 7468468880):
``kill_alive`` exists only under ``linux/`` because ``os.kill(pid, 0)`` reaches
``TerminateProcess`` on Windows, and ``openprocess_alive`` / ``tasklist_alive`` /
``wmic_cmdline`` / ``cim_cmdline`` exist only under ``windows/`` because they
shell out to Windows commands.

Policy stays out: the TTL cache over command-line probes lives in ``pidlock``
(its tests patch ``pidlock._CMDLINE_CACHE`` and ``pidlock.time.monotonic``), and
the probe *order* stays with the caller whose decision depends on it.

Not here yet, deliberately: the POSIX work these need (``/proc`` absence on
macOS, ``systemd`` autostart, launcher scripts) is batch 2/3 of #201.
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from . import windows as _impl
else:
    from . import linux as _impl

#: The submodules, bound to the selected tree so ``platform_parts.detect`` means
#: the same module callers have always reached. Tests patch names on these
#: submodules, so the identity has to be the implementation module, not a facade.
detect = _impl.detect
filelock = _impl.filelock
memory = _impl.memory
procs = _impl.procs
subproc = _impl.subproc

#: The names both implementation packages must export. A caller can never find a
#: public name present on one platform and missing on the other, and
#: ``tests/test_platform_parts.py`` compares both trees against this tuple.
PUBLIC_API = (
    "is_windows",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "platform_name",
    "proc_cmdline",
    "graceful_kwargs",
    "graceful_signal",
    "process_alive",
    "process_state",
    "quiet_kwargs",
    "signal_pid",
    "terminate_tree",
    "total_ram_bytes",
)

for _name in PUBLIC_API:
    globals()[_name] = getattr(_impl, _name)

#: Names that exist on exactly one platform on purpose. They are re-exported
#: where they exist and are simply absent elsewhere - ``platform_parts.kill_alive``
#: on Windows would be a loaded gun, not a convenience.
for _name in ("kill_alive", "openprocess_alive", "tasklist_alive",
              "wmic_cmdline", "cim_cmdline"):
    if hasattr(_impl, _name):
        globals()[_name] = getattr(_impl, _name)


def apply_loopback_reuse(server) -> None:
    """Apply the socket policy for *this* platform to ``server``'s socket.

    Two facts point opposite ways, so the answer is per platform and lives in
    ``linux/sockets.py``:

    * **Windows**: ``SO_REUSEADDR`` lets a second process bind a port that is
      already *listening* - two services exit 0, the second answers nothing.
      Off is correct, so this side returns before touching the socket.
    * **POSIX**: the flag does not permit that (a live listener is still
      refused) and it is what lets a restarted server rebind past ``TIME_WAIT``.
      On is correct, and off is the defect measured on 2026-12-06.

    The ``detect.is_windows()`` guard is not redundant with the package split:
    ``tests/test_iss209_loopback_bind.py`` patches that name to assert "nothing
    touches the socket on Windows", and that file is outside this ticket's
    writable scope. Keeping the guard means the documented seam still works
    while the POSIX behaviour itself lives in the POSIX tree.
    """
    if detect.is_windows():
        return
    _impl.sockets.apply_loopback_reuse(server)


_PLATFORM_ONLY = ("kill_alive", "openprocess_alive", "tasklist_alive",
                  "wmic_cmdline", "cim_cmdline")

#: Assembled from literal lists so a reader (and a linter) sees every name: a
#: star-expansion of a tuple reads as "some computed thing", which is exactly
#: what ``PLE0604`` refuses.
__all__ = [
    "apply_loopback_reuse",
    "detect",
    "filelock",
    "is_windows",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "memory",
    "platform_name",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "procs",
    "quiet_kwargs",
    "signal_pid",
    "subproc",
    "terminate_tree",
    "total_ram_bytes",
] + [_name for _name in _PLATFORM_ONLY if _name in globals()]
