"""systemd ``--user`` backend for login autostart (#204).

Why a user unit and not a system one
-----------------------------------
The thing being started is the supervisor's own engine, which reads
``$HOME``-relative configuration and writes state it owns. A system unit would
run it as a different principal with a different home, so "autostart" would mean
"start something else". ``systemctl --user`` also needs no root, which matches
the ``startup`` backend's promise on Windows (zero elevation).

Read-back is the point
----------------------
``enable`` printing nothing is not evidence. ``is-enabled`` and ``is-active``
are asked afterwards, and the unit file is re-read from disk and compared with
:func:`autostart_unit.render_unit`. Any disagreement is a non-zero exit, never a
warning -- a login job that is enabled but dead is exactly the "looks fine,
keeps failing" shape ``fail_loud.md`` §2.3 forbids.

The runner is injectable
------------------------
``_run`` is the only place that starts a process. Tests substitute it to drive
every branch on a machine without systemd, and to prove the commands issued are
the documented ones.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import autostart_unit
from .autostart_startup import Spec

EXIT_INSTALL_FAILED = 10
EXIT_UNINSTALL_FAILED = 11

#: Wall clock for one ``systemctl`` call. ``daemon-reload`` on a loaded user bus
#: measures in tens of milliseconds; a minute means the bus is not answering.
_TIMEOUT_S = 60.0


def user_unit_dir() -> Path:
    """Where the **manager** looks for user units, asked rather than guessed.

    ``$XDG_CONFIG_HOME`` is the wrong answer: the user manager runs with its own
    environment, so exporting that variable in the calling shell changes where we
    write and not where ``systemctl --user`` reads. Measured on systemd 255:
    ``XDG_CONFIG_HOME=/tmp/x systemctl --user show -p UnitPath`` still lists
    ``/root/.config/systemd/user``. Writing there and then reporting success is
    the "enabled but does not exist" defect this backend exists to prevent.

    Resolution order: explicit override (``SAFKC_SYSTEMD_USER_DIR``, also the
    test seam) → the manager's own ``UnitPath`` → ``~/.config/systemd/user``.
    """
    override = (os.environ.get("SAFKC_SYSTEMD_USER_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    rc, out, _err = _run(["systemctl", "--user", "show", "-p", "UnitPath", "--value"])
    if rc == 0 and out.strip():
        home = Path.home()
        for entry in out.strip().split(":"):
            candidate = Path(entry)
            if candidate.name == "user" and candidate.parent.name == "systemd" \
                    and candidate.is_relative_to(home / ".config"):
                return candidate
    return Path.home() / ".config" / "systemd" / "user"


def unit_path(spec: Spec, unit_dir=None) -> Path:
    """``<unit_dir>/<name>.service``. The directory is injectable (P5 leak fix).

    ``unit_dir`` defaults to :func:`user_unit_dir`; a caller that injects it -
    a test, or a fleet install that must land somewhere else - gets the same
    directory for **read and write**. Before this parameter existed, the read
    side honoured an injection and the write side resolved the real user
    directory, so a test scanned a fake tree and wrote to the operator's own
    login units (Linux validation host incident, 2026-12-09).
    """
    directory = Path(unit_dir) if unit_dir is not None else user_unit_dir()
    return directory / autostart_unit.unit_name(spec.name)


def _run(argv: list[str], timeout: float = _TIMEOUT_S) -> tuple[int, str, str]:
    """Run one ``systemctl --user`` call; a missing binary is an rc, not a raise."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout, proc.stderr


def _systemctl(*args: str) -> tuple[int, str, str]:
    return _run(["systemctl", "--user", *args])


def is_enabled(name: str, systemctl=None) -> str:
    """``systemctl --user is-enabled``'s own word, or ``""`` if it cannot answer."""
    runner = systemctl or _systemctl
    rc, out, _err = runner("is-enabled", autostart_unit.unit_name(name))
    word = out.strip().splitlines()[0].strip() if out.strip() else ""
    return word if rc == 0 else ""


def is_active(name: str, systemctl=None) -> str:
    runner = systemctl or _systemctl
    rc, out, _err = runner("is-active", autostart_unit.unit_name(name))
    word = out.strip().splitlines()[0].strip() if out.strip() else ""
    return word if rc == 0 else ""


def verify(spec: Spec, exe: str, *, systemctl=None,
           unit_dir=None) -> list[str]:
    """Every way the installed unit differs from ``spec``; empty means it matches."""
    path = unit_path(spec, unit_dir)
    if not path.is_file():
        return [f"unit 文件不存在：{path}"]
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"unit 读不回：{type(exc).__name__}: {exc}"]
    fails = autostart_unit.verify_unit_text(spec, exe, text)
    enabled = is_enabled(spec.name, systemctl)
    if enabled != "enabled":
        fails.append(f"is-enabled 不符：期望 enabled，实际 {enabled or '（无输出/非零）'}")
    active = is_active(spec.name, systemctl)
    if active != "active":
        fails.append(f"is-active 不符：期望 active，实际 {active or '（无输出/非零）'}")
    return fails


def install(spec: Spec, exe: str, *, dry_run: bool = False,
            systemctl=_systemctl, unit_dir=None) -> int:
    """Write the unit, ``enable --now`` it, then read everything back.

    ``unit_dir`` and ``systemctl`` are both injectable and the **same** values
    reach the write, the read-back and the systemctl calls: a caller that
    overrides one but not the other is the defect this signature removes.
    """
    path = unit_path(spec, unit_dir)
    text = autostart_unit.render_unit(spec, exe)
    if dry_run:
        print("[autostart] backend=systemd（干跑，未落盘）")
        print(f"  target : {path}")
        print(f"  enable : systemctl --user enable --now {autostart_unit.unit_name(spec.name)}")
        print("  content:")
        for line in text.splitlines():
            print("    " + line)
        print(f"[autostart] 当前状态：{'已存在' if path.is_file() else '未安装'}")
        return 0

    existing = ""
    if path.is_file():
        try:
            existing = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[autostart] 读取现有 unit 失败（将覆盖）：{exc}", file=sys.stderr)
    if existing != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"[autostart] 写 unit 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_INSTALL_FAILED

    rc, _out, err = systemctl("daemon-reload")
    if rc != 0:
        print(f"[autostart] systemctl --user daemon-reload 失败：{err.strip()[:300]}",
              file=sys.stderr)
        return EXIT_INSTALL_FAILED
    rc, _out, err = systemctl("enable", "--now", autostart_unit.unit_name(spec.name))
    if rc != 0:
        print(f"[autostart] systemctl --user enable --now 失败：{err.strip()[:300]}",
              file=sys.stderr)
        return EXIT_INSTALL_FAILED

    fails = verify(spec, exe, systemctl=systemctl, unit_dir=unit_dir)
    if fails:
        print("[autostart] 写入后回读校验失败：", file=sys.stderr)
        for item in fails:
            print("  x " + item, file=sys.stderr)
        return EXIT_INSTALL_FAILED
    print(f"[autostart] 安装成功并已回读验证：{path}")
    print(f"[autostart] is-enabled=enabled is-active=active（{spec.name}）")
    return 0


def uninstall(spec: Spec, *, dry_run: bool = False, systemctl=_systemctl,
              unit_dir=None) -> int:
    """``disable --now``, remove the unit, then prove both are gone."""
    name = autostart_unit.unit_name(spec.name)
    path = unit_path(spec, unit_dir)
    if dry_run:
        print("[autostart] backend=systemd（干跑，不卸载）")
        print(f"  would run    : systemctl --user disable --now {name}")
        print(f"  would remove : {path}")
        print(f"[autostart] 当前状态：{'存在（真跑会删）' if path.is_file() else '不存在'}")
        return 0

    rc, _out, err = systemctl("disable", "--now", name)
    if rc != 0 and path.is_file():
        # A unit file we own still present is "disable failed", not "already
        # gone"; reporting success here would leave a login job running.
        print(f"[autostart] systemctl --user disable --now 失败：{err.strip()[:300]}",
              file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[autostart] 删除 unit 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    systemctl("daemon-reload")

    if path.is_file():
        print(f"[autostart] 卸载后 unit 仍在：{path}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    if is_enabled(spec.name, systemctl) == "enabled":
        print(f"[autostart] 卸载后仍为 enabled：{name}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    print(f"[autostart] 已卸载（回读确认查无）：{path}")
    return 0
