"""Windows physical memory: ``GlobalMemoryStatusEx``, no third-party import.

Answering 0 for "could not ask" is forbidden (``fail_loud.md`` §2.3): the
caller is the one that decides to warn and fall back, so this raises instead.
"""
from __future__ import annotations


def _total_ram_bytes() -> int:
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


def total_ram_bytes() -> int:
    """Total physical memory in bytes.

    Raises ``OSError`` / ``AttributeError`` when the platform cannot answer; the
    caller owns the warn-and-continue decision.
    """
    return _total_ram_bytes()


__all__ = ["total_ram_bytes"]
