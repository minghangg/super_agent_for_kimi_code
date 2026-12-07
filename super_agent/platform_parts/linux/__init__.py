"""The POSIX implementation, as a package the dispatcher can select.

Every public name the package-level ``platform_parts`` promises is exported here,
so a caller never needs to know which directory it came from. ``kill_alive`` is
exported here and nowhere else: ``os.kill(pid, 0)`` terminates the target on
Windows, so the Windows package must not carry it (SR ruling on #211, cid
7468468880).

Imports use the ``name as name`` form on purpose: each one is a deliberate
re-export that ``__all__`` advertises, and the redundant alias is what tells a
linter that the import is not dead.
"""
from __future__ import annotations

from . import detect, filelock, memory, procs, sockets, subproc
from .detect import is_windows as is_windows
from .detect import platform_name as platform_name
from .filelock import acquire as lock_acquire
from .filelock import acquire_until as lock_acquire_until
from .filelock import release as lock_release
from .memory import total_ram_bytes as total_ram_bytes
from .procs import kill_alive as kill_alive
from .procs import proc_cmdline as proc_cmdline
from .procs import process_alive as process_alive
from .procs import process_state as process_state
from .subproc import quiet_kwargs as quiet_kwargs

#: The names both platform packages must export. ``tests/test_platform_parts.py``
#: compares the two packages against this list and against each other.
PUBLIC_API = (
    "is_windows",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "platform_name",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "quiet_kwargs",
    "total_ram_bytes",
)

__all__ = [
    "detect",
    "filelock",
    "is_windows",
    "kill_alive",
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
    "sockets",
    "subproc",
    "total_ram_bytes",
]
