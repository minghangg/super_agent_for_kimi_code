"""Which autostart backend a host gets, and the POSIX install/uninstall forks.

Why this is a module rather than two ``if`` statements
------------------------------------------------------
Choosing a backend and *installing through it* were the same branch in
``autostart_install``. Adding two POSIX backends there would have put three
platform-specific flows into a file that already packs a Windows registrar, a
verifier and a shim; and the decision itself ("is systemd usable here?") is a
host fact, not a step of any one flow.

The Windows paths are **passed in**, not imported: ``startup_install`` and the
``scheduled`` half both live in ``autostart_install`` and both reach the caller's
injected config. Taking them as callables keeps this module free of the binding
global, so it stays testable on its own.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass

from . import autostart_cron, autostart_systemd
from .autostart_startup import Spec

WINDOWS_BACKENDS = ("startup", "scheduled")
POSIX_BACKENDS = ("systemd", "cron")

#: Names a user may pass to ``--backend``. Kept as one tuple so the argparse
#: ``choices`` in every caller stays the same object as the validation below.
BACKENDS = WINDOWS_BACKENDS + POSIX_BACKENDS

#: Login-start hooks that only exist on Windows. Asking for one on POSIX is a
#: configuration error; silently honouring it would install nothing.
WINDOWS_ONLY = WINDOWS_BACKENDS


@dataclass(frozen=True)
class Host:
    """The two facts the choice rests on, read once so a test can override them."""

    on_windows: bool
    has_systemd: bool


def detect(*, on_windows: bool | None = None,
           which=shutil.which) -> Host:
    """Probe the host. Both inputs are injectable for the same reason as ``_run``."""
    from . import platform_parts

    if on_windows is None:
        on_windows = platform_parts.is_windows()
    return Host(on_windows=on_windows, has_systemd=bool(which("systemctl")))


def default_backend(host: Host) -> str:
    """``startup`` on Windows, ``systemd`` where it exists, else ``cron``.

    ``cron`` is the last resort because ``@reboot`` fires at boot rather than at
    login and cannot report liveness; ``systemd --user`` can, so it wins
    whenever the host offers it.
    """
    if host.on_windows:
        return "startup"
    return "systemd" if host.has_systemd else "cron"


def detect_default(*, which=None) -> str:
    """The backend name this host would use, probed now. A one-line convenience."""
    return default_backend(detect(which=which) if which else detect())


def resolve(requested: str, *, host: Host | None = None) -> tuple[str, str]:
    """``(backend, problem)``. ``problem`` is non-empty only when the ask cannot work.

    An empty request means "pick one". An unknown name and a Windows-only name on
    POSIX are both refused with a reason instead of falling back -- a fallback
    here would install a different mechanism than the caller asked for and still
    print success.
    """
    host = host or detect()
    name = (requested or "").strip().lower()
    if not name:
        return default_backend(host), ""
    if name not in BACKENDS:
        return "", f"未知后端 {requested!r}（可选：{'/'.join(BACKENDS)}）"
    if not host.on_windows and name in WINDOWS_ONLY:
        return "", (f"后端 {name} 只在 Windows 可用；"
                    f"本机请用 {'/'.join(POSIX_BACKENDS)}")
    if host.on_windows and name in POSIX_BACKENDS:
        return "", (f"后端 {name} 只在 POSIX 可用；"
                    f"本机请用 {'/'.join(WINDOWS_BACKENDS)}")
    return name, ""


def posix_install(backend: str, spec: Spec, exe: str, *, dry_run: bool = False,
                  unit_dir=None, crontab=None, systemctl=None) -> int:
    """Install through one POSIX backend. ``backend`` must already be resolved.

    Every injection is forwarded to the backend that writes: ``unit_dir`` to
    systemd, ``crontab`` to cron (a ``(read, write)`` pair), ``systemctl`` as
    the runner seam. A parameter that stops at this function and never reaches
    the write is exactly how a test wrote to a real login directory (on the
    Linux validation host, 2026-12-09) - so each one is *required* to be passed through here.
    """
    if backend == "systemd":
        # None means "the real systemctl": the backend default only applies
        # when the caller passes nothing at all, so a None arriving here from
        # an explicit kwarg must be replaced, not forwarded.
        return autostart_systemd.install(
            spec, exe, dry_run=dry_run,
            systemctl=systemctl or autostart_systemd._systemctl,
            unit_dir=unit_dir)
    if backend == "cron":
        read, write = crontab if crontab is not None else (None, None)
        return autostart_cron.install(spec, exe, dry_run=dry_run, read=read,
                                      write=write)
    raise ValueError(f"不是 POSIX 后端：{backend!r}")


def posix_uninstall(backend: str, spec: Spec, *, dry_run: bool = False,
                    unit_dir=None, crontab=None, systemctl=None) -> int:
    if backend == "systemd":
        return autostart_systemd.uninstall(spec, dry_run=dry_run,
                                           systemctl=systemctl, unit_dir=unit_dir)
    if backend == "cron":
        read, write = crontab if crontab is not None else (None, None)
        return autostart_cron.uninstall(spec, dry_run=dry_run, read=read,
                                        write=write)
    raise ValueError(f"不是 POSIX 后端：{backend!r}")
