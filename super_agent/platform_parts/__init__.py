"""``super_agent/platform_parts`` - the one place platform differences live.

#201 batch 1: there was no such place. Twenty ``os.name == "nt"`` comparisons,
five process-liveness probes, three command-line probes and four copies of the
same byte-lock fork were spread over the package, so "does this work on Linux"
could only be answered by reading all of them.

The batch-1 rule is **behaviour unchanged**: this package is a move plus a
name, not a rewrite. Every host module keeps a same-named forwarder, because
existing tests patch those names on the host module (``pidlock._wmic_cmdline``,
``decide_watch._pid_alive``) and a moved name would silently stop reaching the
code under test.

Modules:

* :mod:`.detect` - ``is_windows()`` / ``platform_name()``;
* :mod:`.procs` - liveness (``process_state`` / ``process_alive``) and the
  ``tasklist`` / ``os.kill`` / ``wmic`` / CIM / ``/proc`` building blocks;
* :mod:`.filelock` - ``acquire`` / ``release`` for the byte-range OS lock;
* :mod:`.memory` - ``total_ram_bytes()`` (``GlobalMemoryStatusEx`` / ``sysconf``);
* :mod:`.subproc` - ``quiet_kwargs()`` for child processes.

Policy stays out: the TTL cache over command-line probes lives in
``pidlock`` (its tests patch ``pidlock._CMDLINE_CACHE`` and
``pidlock.time.monotonic``), and the probe *order* stays with the caller whose
decision depends on it. What moved is only the part that differs by platform.

Not here yet, deliberately: the POSIX work these need (``/proc`` absence on
macOS, ``systemd`` autostart, launcher scripts) is batch 2/3 of #201.
"""
from __future__ import annotations

from .detect import is_windows, platform_name
from .filelock import acquire as lock_acquire
from .filelock import acquire_until as lock_acquire_until
from .filelock import release as lock_release
from .memory import total_ram_bytes
from .procs import (
    cim_cmdline,
    kill_alive,
    proc_cmdline,
    process_alive,
    process_state,
    tasklist_alive,
    wmic_cmdline,
)
from .subproc import quiet_kwargs

__all__ = [
    "cim_cmdline",
    "is_windows",
    "kill_alive",
    "lock_acquire",
    "lock_acquire_until",
    "lock_release",
    "platform_name",
    "proc_cmdline",
    "process_alive",
    "process_state",
    "quiet_kwargs",
    "tasklist_alive",
    "total_ram_bytes",
    "wmic_cmdline",
]
