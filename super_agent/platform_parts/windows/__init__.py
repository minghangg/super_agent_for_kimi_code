"""The Windows implementation, as a package the dispatcher can select.

Every public name the package-level ``platform_parts`` promises is exported here,
so a caller never needs to know which directory it came from. The platform-only
probes (``openprocess_alive`` / ``tasklist_alive`` / ``wmic_cmdline`` /
``cim_cmdline``) are exported too, because Windows callers reach them by name;
they have no POSIX counterpart and are not required to have one (SR ruling on
#211, cid 7468468880).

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
from .procs import cim_cmdline as cim_cmdline
from .procs import openprocess_alive as openprocess_alive
from .procs import proc_cmdline as proc_cmdline
from .procs import process_alive as process_alive
from .procs import process_state as process_state
from .procs import tasklist_alive as tasklist_alive
from .procs import terminate_tree as terminate_tree
from .procs import wmic_cmdline as wmic_cmdline
from .subproc import graceful_kwargs as graceful_kwargs
from .subproc import graceful_signal as graceful_signal
from .subproc import quiet_kwargs as quiet_kwargs
from .subproc import signal_pid as signal_pid

#: The names both platform packages must export. ``tests/test_platform_parts.py``
#: compares the two packages against this list and against each other.
PUBLIC_API = (
    "graceful_kwargs",
    "graceful_signal",
    "is_windows",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "platform_name",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "quiet_kwargs",
    "signal_pid",
    "terminate_tree",
    "total_ram_bytes",
)

__all__ = [
    "cim_cmdline",
    "detect",
    "filelock",
    "graceful_kwargs",
    "graceful_signal",
    "is_windows",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "memory",
    "openprocess_alive",
    "platform_name",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "procs",
    "quiet_kwargs",
    "signal_pid",
    "sockets",
    "subproc",
    "tasklist_alive",
    "total_ram_bytes",
    "wmic_cmdline",
]
