"""The one login-autostart entry a fleet deployment gets: the controller itself.

Why this module exists
----------------------
The P5 invariant is "the controller owns the project processes; the OS registers
the **controller only**". S3's controller has no entry of its own yet - the
legacy autostart registrations all name the single-project launcher
(``DecisionWatch`` / ``KimiMonitor`` / ``WssBus``). Registering a per-project
entry would recreate the duplicate-spawn failure the fleet exists to remove, so
this module builds exactly one spec and refuses to install it while a legacy
single-project entry is present on the same machine.

Mutual exclusion: refuse, do not silently replace
-------------------------------------------------
Two resident shapes on one host mean two process owners for the same runtime
roots. Replacing a legacy entry automatically would remove a registration the
operator made deliberately, and the legacy module still believes it owns it. So
:func:`legacy_entries` **names** what it found and the install is refused
(``EXIT_CONFLICT``) until the operator removes it with that module's own
command. An unreadable store is refused too: "cannot prove exclusivity" is not
"exclusive".

Platform differences stay in the existing seams
-----------------------------------------------
Windows uses the startup-folder backend (``autostart_vbs_flow``); POSIX uses
``systemd --user`` or ``crontab`` through
:func:`super_agent.autostart_backend.posix_install`. This module adds no
platform branch of its own beyond choosing which backend name to hand over.
The ``scheduled`` backend is refused here: it needs UAC and a per-part task
table, neither of which this entry has.

The write path and the read path share one injection, or install refuses
-----------------------------------------------------------------------
Every store directory this module *reads* (``startup_dir``/``unit_dir``) and
every writer it *writes through* (``crontab``, ``systemctl``) is an injectable
parameter, and ``install`` passes each one to the code that writes. That is a
rule, not a convenience: an earlier revision honoured ``unit_dir`` in the
scanner but let the POSIX writer resolve the operator's real
``~/.config/systemd/user``, so a test that injected a fake tree scanned the fake
tree and wrote the real one (Linux validation host incident, 2026-12-09).

The guard is :func:`_write_path_problem`: when the caller injected a directory
but the path the writer would produce lands outside it, the install is refused
(``EXIT_INPUT``) before anything is written. Injecting nothing keeps the
operator's real paths - that is the production call, and it is unchanged.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import (
    autostart,
    autostart_backend,
    autostart_cron,
    autostart_startup,
    autostart_systemd,
)
from .autostart_startup import Spec

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_CONFLICT = 6
EXIT_INSTALL_FAILED = autostart.EXIT_STARTUP_INSTALL_FAILED        # 10
EXIT_UNINSTALL_FAILED = autostart.EXIT_STARTUP_UNINSTALL_FAILED    # 11

#: The controller's single entry name.
FLEET_NAME = "FleetController"

#: Names the legacy single-project modules register. A fleet may not coexist
#: with any of them on one machine (one resident shape, one process owner).
LEGACY_NAMES = ("DecisionWatch", "KimiMonitor", "WssBus")

#: The module the entry runs (``fleet_cli`` is the only fleet entry point).
FLEET_MODULE = "super_agent.fleet_cli"


def spec_for(specs_path, control_root) -> Spec:
    """The controller's ``Spec``: ``python -m super_agent.fleet_cli ... serve``.

    ``workdir`` is the specs file's directory (it must exist for the Windows
    startup backend's ``CurrentDirectory``). Nothing is guessed: an absent specs
    path is refused before a spec is built.
    """
    specs = Path(specs_path).expanduser().resolve()
    if not specs.is_file():
        raise ValueError(f"specs 文件不存在：{specs}")
    root = Path(control_root).expanduser().resolve()
    return Spec(name=FLEET_NAME, script=Path(__file__), module=FLEET_MODULE,
                args=["--specs", str(specs), "--control-root", str(root),
                      "serve"],
                workdir=specs.parent)


# ------------------------------------------------------------------ stores
def _store_entries(name: str, *, stores, startup_dir=None, unit_dir=None,
                   crontab=None) -> tuple[list[str], list[str]]:
    """``(found, unchecked)`` for one name across the stores that apply here.

    ``stores`` names which mechanisms this host has. Asking a POSIX-only store
    on Windows answers "the tool is missing", which is not evidence of
    exclusivity - but it is also not a fault, so it is not consulted at all. A
    store that does apply and cannot be read is ``unchecked``, and the caller
    refuses on it: "could not look" never means "not there".
    """
    found: list[str] = []
    unchecked: list[str] = []
    if "startup" in stores:
        folder = Path(startup_dir) if startup_dir is not None else             autostart_startup.startup_dir()
        found.extend(_file_hit(folder / f"{name}.vbs", unchecked))
    if "systemd" in stores:
        directory = Path(unit_dir) if unit_dir is not None else             autostart_systemd.user_unit_dir()
        found.extend(_file_hit(directory / f"{name}.service", unchecked))
    if "cron" in stores:
        try:
            text = _cron_read(crontab)
        except Exception as exc:        # noqa: BLE001  unreadable is a fact
            unchecked.append(f"crontab: {type(exc).__name__}: {exc}")
        else:
            found.extend(f"crontab: {line.strip()}"
                         for line in _cron_lines(text, name))
    return found, unchecked


def _file_hit(path: Path, unchecked: list) -> list:
    try:
        return [str(path)] if path.is_file() else []
    except OSError as exc:
        unchecked.append(f"{path}: {type(exc).__name__}: {exc}")
        return []


def _cron_read(crontab):
    """The crontab text through an injected reader, a ``(read, write)`` pair, or
    the real one. One reader function serves scanner, install and uninstall."""
    if crontab is None:
        return autostart_cron.read_crontab()
    if isinstance(crontab, tuple):
        return crontab[0]()
    return crontab()


def _cron_lines(text: str, name: str) -> list[str]:
    """This entry's ``@reboot`` lines, matched by the shared cron marker."""
    from . import autostart_unit

    return autostart_unit.cron_lines(text, name)


def host_stores(host=None) -> tuple[str, ...]:
    """The mechanisms this host actually has (Windows: the startup folder only)."""
    host = host or autostart_backend.detect()
    if host.on_windows:
        return ("startup",)
    return ("systemd", "cron") if host.has_systemd else ("cron",)


def legacy_entries(*, startup_dir=None, unit_dir=None, crontab=None,
                   stores=None, host=None) -> tuple[list[str], list[str]]:
    """``(found, unchecked)`` across :data:`LEGACY_NAMES`."""
    stores = stores or host_stores(host)
    found: list[str] = []
    unchecked: list[str] = []
    for name in LEGACY_NAMES:
        hits, bad = _store_entries(name, stores=stores, startup_dir=startup_dir,
                                   unit_dir=unit_dir, crontab=crontab)
        found.extend(hits)
        unchecked.extend(bad)
    return found, unchecked


def fleet_entries(*, startup_dir=None, unit_dir=None, crontab=None,
                  stores=None, host=None) -> list[str]:
    """Every entry currently installed for :data:`FLEET_NAME`."""
    found, _unchecked = _store_entries(
        FLEET_NAME, stores=stores or host_stores(host), startup_dir=startup_dir,
        unit_dir=unit_dir, crontab=crontab)
    return found


# ------------------------------------------------------------------ guard
def _write_path_problem(*, backend: str, spec: Spec, unit_dir=None,
                        startup_dir=None) -> str:
    """Why the writer would not land inside the injected directory; ``""`` = fine.

    Asked **before** any write. Only an injected directory is checked - the
    production call injects nothing and must keep resolving the real paths - and
    the comparison is on resolved paths, so ``..`` cannot smuggle a write out.
    """
    try:
        if backend == "systemd" and unit_dir is not None:
            target = autostart_systemd.unit_path(spec, unit_dir).resolve()
            inside = Path(unit_dir).expanduser().resolve()
            if inside not in target.parents and target.parent != inside:
                return (f"注入 unit_dir={unit_dir}，但写路径解析到 {target}"
                        f"（不在注入目录内）；拒绝写入")
        if backend == "startup" and startup_dir is not None:
            target = spec.startup_file.resolve()
            inside = Path(startup_dir).expanduser().resolve()
            if inside not in target.parents and target.parent != inside:
                return (f"注入 startup_dir={startup_dir}，但写路径解析到 {target}"
                        f"（不在注入目录内）；拒绝写入")
    except OSError as exc:
        return f"无法解析写路径（{type(exc).__name__}: {exc}）"
    return ""


def _cron_write_problem(backend: str, crontab) -> str:
    """Why a cron install with a reader-only injection must not proceed."""
    if backend != "cron" or crontab is None or isinstance(crontab, tuple):
        return ""
    return ("注入的 crontab 只是读取口；写入口未注入 ⇒ 拒绝写真实 crontab。"
            "请用 crontab=(read, write) 成对注入")


# ------------------------------------------------------------------ install
def install(specs_path, control_root, *, backend: str = "", dry_run: bool = False,
            host=None, startup_dir=None, unit_dir=None, crontab=None,
            windowless=None, systemctl=None) -> int:
    """Register the controller entry, or say why not. Idempotent.

    A repeated call leaves exactly one entry: the startup backend compares file
    content, systemd compares the unit text, and cron upserts its marker line.

    Every injection reaches the writer (see the module docstring): ``unit_dir``/
    ``systemctl`` to systemd, ``crontab`` to cron as a ``(read, write)`` pair,
    ``startup_dir`` to the startup backend through ``autostart_startup``.
    ``systemctl`` exists for the case the caller must not run systemd at all.
    """
    try:
        spec = spec_for(specs_path, control_root)
    except ValueError as exc:
        print(f"[fleet-autostart] {exc}", file=sys.stderr)
        return EXIT_INPUT
    name, problem = autostart_backend.resolve(
        backend, host=host or autostart_backend.detect())
    if problem:
        print(f"[fleet-autostart] {problem}", file=sys.stderr)
        return EXIT_INPUT
    if name == "scheduled":
        print("[fleet-autostart] scheduled 后端需要 UAC 与 autostart.tasks 表，"
              "本入口不注册它；请用 startup/systemd/cron", file=sys.stderr)
        return EXIT_INPUT

    found, unchecked = legacy_entries(startup_dir=startup_dir, unit_dir=unit_dir,
                                      crontab=crontab, host=host)
    if unchecked:
        for line in unchecked:
            print(f"[fleet-autostart] 无法确认互斥：{line}", file=sys.stderr)
        return EXIT_CONFLICT
    if found:
        print("[fleet-autostart] 拒绝注册：本机已有单项目自启项，"
              "同一台机器只能有一种常驻形态", file=sys.stderr)
        for line in found:
            print(f"  - {line}", file=sys.stderr)
        print("[fleet-autostart] 请先用对应模块卸载它（legacy 的 --uninstall-autostart），"
              "再注册 fleet", file=sys.stderr)
        return EXIT_CONFLICT

    problem = (_cron_write_problem(name, crontab)
               or _write_path_problem(backend=name, spec=spec,
                                      unit_dir=unit_dir,
                                      startup_dir=startup_dir))
    if problem:
        print(f"[fleet-autostart] {problem}", file=sys.stderr)
        return EXIT_INPUT
    if name == "startup":
        exe, note = (windowless or autostart.windowless_python)()
        from . import autostart_vbs_flow

        return autostart_vbs_flow.install(spec, exe, note, dry_run=dry_run,
                                          exit_failed=EXIT_INSTALL_FAILED)
    return autostart_backend.posix_install(
        name, spec, sys.executable, dry_run=dry_run, unit_dir=unit_dir,
        crontab=_cron_pair(crontab), systemctl=systemctl)


def _cron_pair(crontab):
    """``crontab`` normalised to the ``(read, write)`` pair, or ``None``.

    A **pair** is the only injection that can drive a write, because a write
    needs both ends: the text to merge and the text to store. A lone callable is
    a reader for the scanner (the shape :func:`_store_entries` accepts) and is
    refused for cron installs - see :func:`_cron_write_problem` - rather than
    letting the missing writer fall back to the operator's real crontab.
    """
    if crontab is None:
        return None
    if isinstance(crontab, tuple):
        return crontab
    return None


def remove(*, backend: str = "", dry_run: bool = False, host=None,
           startup_dir=None, unit_dir=None, crontab=None, systemctl=None) -> int:
    """Remove the controller entry only; legacy entries are left alone."""
    name, problem = autostart_backend.resolve(
        backend, host=host or autostart_backend.detect())
    if problem:
        print(f"[fleet-autostart] {problem}", file=sys.stderr)
        return EXIT_INPUT
    if name == "scheduled":
        print("[fleet-autostart] 本入口不管理 scheduled 任务", file=sys.stderr)
        return EXIT_INPUT
    if name == "startup":
        folder = Path(startup_dir) if startup_dir is not None else \
            autostart_startup.startup_dir()
        from . import autostart_vbs_flow

        return autostart_vbs_flow.uninstall(folder / f"{FLEET_NAME}.vbs",
                                            dry_run=dry_run,
                                            exit_failed=EXIT_UNINSTALL_FAILED)
    spec = Spec(name=FLEET_NAME, script=Path(__file__), module=FLEET_MODULE,
                workdir=Path.cwd())
    return autostart_backend.posix_uninstall(
        name, spec, dry_run=dry_run, unit_dir=unit_dir,
        crontab=_cron_pair(crontab), systemctl=systemctl)


__all__ = [
    "EXIT_CONFLICT",
    "EXIT_INPUT",
    "EXIT_INSTALL_FAILED",
    "EXIT_OK",
    "EXIT_UNINSTALL_FAILED",
    "FLEET_MODULE",
    "FLEET_NAME",
    "LEGACY_NAMES",
    "fleet_entries",
    "host_stores",
    "install",
    "legacy_entries",
    "remove",
    "spec_for",
]
