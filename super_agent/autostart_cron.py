"""crontab fallback backend for login autostart (#204).

When a user is not on a systemd host
------------------------------------
``systemctl --user`` needs a user bus. On a container, a bare VM, or a distro
without systemd, ``@reboot`` in the user crontab is the only login-adjacent hook
available. The Issue is explicit that this is **not** a degraded stand-in for
systemd (判据 4「无降级」): this module implements the whole contract -- write,
read back, and refuse to report success on disagreement -- and a host with
systemd runs that backend instead.

Why the entry carries a marker
------------------------------
A crontab is shared with every other job the user has. Removal therefore matches
:data:`autostart_unit.CRON_MARKER` plus the spec's own name, so uninstalling one
part never touches the other, and no user line is ever "the one that looks
like ours".

Cannot verify, will not claim
----------------------------
``crontab -l`` exits 1 on an empty crontab, and that is an answer ("nothing
installed"), not a failure. Any other non-zero exit means the crontab cannot be
read, and installing on top of an unreadable file risks overwriting the user's
jobs -- so that path stops with a non-zero code instead of proceeding.
"""
from __future__ import annotations

import subprocess
import sys

from . import autostart_unit
from .autostart_startup import Spec

EXIT_INSTALL_FAILED = 10
EXIT_UNINSTALL_FAILED = 11

_TIMEOUT_S = 30.0


class CronError(RuntimeError):
    """The crontab exists but cannot be read or written."""


def _run(argv: list[str], stdin_text: str | None = None,
         timeout: float = _TIMEOUT_S) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              input=stdin_text, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout, proc.stderr


def read_crontab() -> str:
    """The current crontab; ``""`` only when crontab explicitly says it is empty."""
    rc, out, err = _run(["crontab", "-l"])
    if rc == 0:
        return out
    if "no crontab for" in (err or "").lower():
        return ""
    raise CronError(f"crontab -l 失败（rc={rc}）：{(err or out).strip()[:200]}")


def write_crontab(text: str) -> None:
    rc, _out, err = _run(["crontab", "-"], stdin_text=text)
    if rc != 0:
        raise CronError(f"crontab - 写入失败（rc={rc}）：{err.strip()[:200]}")


def verify(spec: Spec, exe: str, *, read=None) -> list[str]:
    """``[]`` iff the crontab holds exactly one line for ``spec.name`` and it matches."""
    try:
        text = (read or read_crontab)()
    except CronError as exc:
        return [str(exc)]
    found = autostart_unit.cron_lines(text, spec.name)
    if not found:
        return [f"crontab 里没有 {spec.name} 的条目"]
    expected = autostart_unit.render_cron_line(spec, exe)
    if found != [expected]:
        return [(f"crontab 条目不符：期望 1 条 {expected.strip()!r}，"
                 f"实际 {len(found)} 条 {found[0].strip()!r}")]
    return []


def install(spec: Spec, exe: str, *, dry_run: bool = False,
            read=None, write=None) -> int:
    """Add ``@reboot`` for ``spec``, then re-read the crontab and compare.

    ``read``/``write`` are the crontab seams, both injectable. The **same**
    pair reaches the read, the write and the read-back: an install that reads a
    fake crontab and writes the real one is the defect this signature removes.
    """
    read = read or read_crontab
    write = write or write_crontab
    line = autostart_unit.render_cron_line(spec, exe)
    try:
        current = read()
    except CronError as exc:
        print(f"[autostart] {exc}", file=sys.stderr)
        return EXIT_INSTALL_FAILED

    if dry_run:
        print("[autostart] backend=cron（干跑，未写入）")
        print(f"  将追加 : {line.strip()}")
        already = autostart_unit.cron_lines(current, spec.name)
        print(f"[autostart] 当前状态：{'已安装' if already else '未安装'}")
        return 0

    new_text, replaced = autostart_unit.upsert_cron_entry(current, spec.name, line)
    if replaced:
        print(f"[autostart] 已安装但内容不一致 ⇒ 覆盖（替换 {replaced} 条）")
    try:
        write(new_text)
    except CronError as exc:
        print(f"[autostart] {exc}", file=sys.stderr)
        return EXIT_INSTALL_FAILED

    fails = verify(spec, exe, read=read)
    if fails:
        print("[autostart] 写入后回读校验失败：", file=sys.stderr)
        for item in fails:
            print("  x " + item, file=sys.stderr)
        return EXIT_INSTALL_FAILED
    print(f"[autostart] 安装成功并已回读验证：@reboot {spec.name}")
    return 0


def uninstall(spec: Spec, *, dry_run: bool = False, read=None,
              write=None) -> int:
    """Remove ``spec``'s marker line and prove none is left."""
    name = spec.name
    read = read or read_crontab
    write = write or write_crontab
    try:
        current = read()
    except CronError as exc:
        print(f"[autostart] {exc}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED

    if dry_run:
        removed = len(autostart_unit.cron_lines(current, name))
        print("[autostart] backend=cron（干跑，不删除）")
        print(f"  would remove : {removed} 条 @reboot {name}")
        print(f"[autostart] 当前状态：{'存在（真跑会删）' if removed else '不存在（无需删）'}")
        return 0

    if not autostart_unit.cron_lines(current, name):
        print("[autostart] 未安装（crontab 无该条目），无需卸载")
        return 0
    new_text, removed = autostart_unit.strip_cron_entry(current, name)
    try:
        write(new_text)
    except CronError as exc:
        print(f"[autostart] {exc}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    try:
        leftover = autostart_unit.cron_lines(read(), name)
    except CronError as exc:
        print(f"[autostart] 卸载后无法回读：{exc}", file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    if leftover:
        print(f"[autostart] 卸载后仍有 {len(leftover)} 条：{leftover[0].strip()}",
              file=sys.stderr)
        return EXIT_UNINSTALL_FAILED
    print(f"[autostart] 已卸载（回读确认查无，移除 {removed} 条）")
    return 0
