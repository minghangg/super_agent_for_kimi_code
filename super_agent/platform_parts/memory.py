"""Physical memory as the platform reports it, without a third-party import.

Moved out of ``dev_quota.machine_info`` (#201 batch 1) for the reason the charter
gives: this is the part that differs by platform, and it was the last such block
still living in a business module. ``dev_quota`` keeps its warn-and-continue
policy; this module only answers the number, or raises so the caller can say so.

Two branches, both standard library:

* Windows - ``GlobalMemoryStatusEx`` through ``ctypes``;
* POSIX - ``os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")``.

A branch that cannot answer raises rather than returning 0: "no memory" and
"could not ask" must not look alike (``fail_loud.md`` §2.3), and the caller is
the one that decides to warn and fall back.
"""
from __future__ import annotations

import os

from .detect import is_windows


def _windows_total() -> int:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(stat)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        raise OSError("GlobalMemoryStatusEx 返回失败")
    return int(stat.ullTotalPhys)


def _posix_total() -> int:
    if not hasattr(os, "sysconf"):
        raise AttributeError("本平台没有 os.sysconf")
    pages = os.sysconf("SC_PHYS_PAGES")
    page_size = os.sysconf("SC_PAGE_SIZE")
    if not pages or not page_size:
        raise ValueError(f"sysconf 未给出内存页数（pages={pages!r} size={page_size!r}）")
    return int(pages) * int(page_size)


def total_ram_bytes() -> int:
    """Total physical memory in bytes.

    Raises ``OSError`` / ``AttributeError`` / ``ValueError`` when the platform
    cannot answer; the caller owns the warn-and-continue decision.
    """
    if is_windows():
        return _windows_total()
    return _posix_total()
