"""The startup-folder install/uninstall flow, shared by both Windows callers.

Why this module exists (#204)
-----------------------------
``decide_watch_parts.autostart_install.startup_install`` and
``monitor.Monitor.startup_install`` performed **the same** sequence --
render, compare with the existing file, write atomically, verify by reading
back, and map every failure onto one exit code -- each in its own copy. Two
copies of "install, then prove it installed" is the defect this repository keeps
paying for (``worker.md`` §3.1.0「禁止重复实现」): one of them gets a fix and the
other keeps the old behaviour.

Difference is injected, not duplicated
--------------------------------------
The only real difference is *which* ``Spec`` and *which* windowless-python probe
a caller uses, so both are parameters. Exit codes stay the caller's: they are
part of each module's documented public surface
(``autostart.EXIT_STARTUP_INSTALL_FAILED`` / ``..._UNINSTALL_FAILED``), and
renumbering them would change what the workbench scripts read.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import autostart_startup as startup_mod


def install(spec: startup_mod.Spec, exe: str, note: str, *,
            dry_run: bool, exit_failed: int) -> int:
    """Install the ``.vbs``, then read it back. ``exit_failed`` on any failure.

    Idempotent on purpose: an identical file is reported as "already installed"
    and not rewritten, so a repeated login-autostart call does not touch the
    mtime of a file Windows is about to execute.

    A ``.vbs`` is Windows-only, so on POSIX a **real** install refuses instead of
    writing a file nothing will ever run. Callers that resolve a backend first
    never reach here on POSIX (#204); the guard is for the direct call, where
    "wrote the file and printed success" would be the exact defect
    ``fail_loud.md`` §2.3 forbids. A dry run stays allowed: it writes nothing,
    and it is how this flow is inspected on a machine that cannot run it.
    """
    from . import platform_parts

    if note:
        print(f"[autostart] 警告：{note}", file=sys.stderr)
    text = startup_mod.render_vbs(spec, exe)
    path = spec.startup_file
    if dry_run:
        print("[autostart] backend=startup（干跑，未落盘）")
        print(f"  target : {path}")
        print("  encode : UTF-16LE + BOM")
        print("  content:")
        for line in text.splitlines():
            print("    " + line)
        print(f"[autostart] 当前状态：{'已存在' if path.is_file() else '未安装'}")
        return 0

    if not platform_parts.is_windows():
        print("[autostart] startup 后端只在 Windows 可用：.vbs 在 POSIX 上不会被任何"
              "登录流程执行。请用 --backend systemd 或 --backend cron。", file=sys.stderr)
        return exit_failed

    if path.is_file():
        try:
            old = startup_mod.read_vbs(path)
        except OSError as exc:
            old = ""
            print(f"[autostart] 读取现有文件失败（将覆盖）：{exc}", file=sys.stderr)
        if old == text:
            print("[autostart] 已安装（内容一致，跳过）")
            return 0
        print("[autostart] 已安装但内容不一致 ⇒ 覆盖，变更点：")
        for line in startup_mod.diff_summary(old, text):
            print("  " + line)

    try:
        startup_mod.write_vbs(path, text)
    except OSError as exc:
        print(f"[autostart] 写盘失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return exit_failed
    fails = startup_mod.verify_vbs(spec, exe)
    if fails:
        print("[autostart] 写入后回读校验失败：", file=sys.stderr)
        for item in fails:
            print("  x " + item, file=sys.stderr)
        return exit_failed
    print(f"[autostart] 安装成功并已回读验证：{path}")
    return 0


def uninstall(path: Path, *, dry_run: bool, exit_failed: int) -> int:
    """Delete the ``.vbs`` and prove it is gone.

    ``dry_run`` must not delete: an earlier revision of this flow ignored it and
    removed a live autostart entry on a "preview" run (QA18-4).
    """
    if dry_run:
        print("[autostart] backend=startup（干跑，不删除）")
        print(f"  would remove : {path}")
        print(f"[autostart] 当前状态：{'存在（真跑会删）' if path.is_file() else '不存在（无需删）'}")
        return 0
    if not path.is_file():
        print("[autostart] 未安装（文件不存在），无需卸载")
        return 0
    try:
        path.unlink()
    except OSError as exc:
        print(f"[autostart] 删除失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return exit_failed
    if path.is_file():
        print(f"[autostart] 卸载后文件仍存在：{path}", file=sys.stderr)
        return exit_failed
    print(f"[autostart] 已卸载（回读确认查无）：{path}")
    return 0
