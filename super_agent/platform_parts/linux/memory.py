"""POSIX physical memory: ``sysconf``, and a raise when it cannot answer.

Answering 0 for "could not ask" is forbidden (``fail_loud.md`` §2.3): the
caller is the one that decides to warn and fall back, so this raises instead.
``os.sysconf`` itself does not exist on every POSIX build, which is why the
missing-attribute case has its own error rather than a guessed number.
"""
from __future__ import annotations

import os


def _total_ram_bytes() -> int:
    if not hasattr(os, "sysconf"):
        raise AttributeError("本平台没有 os.sysconf")
    pages = os.sysconf("SC_PHYS_PAGES")
    page_size = os.sysconf("SC_PAGE_SIZE")
    if not pages or not page_size:
        raise ValueError(f"sysconf 未给出内存页数（pages={pages!r} size={page_size!r}）")
    return int(pages) * int(page_size)


def total_ram_bytes() -> int:
    """Total physical memory in bytes.

    Raises ``AttributeError`` / ``ValueError`` when the platform cannot answer;
    the caller owns the warn-and-continue decision.
    """
    return _total_ram_bytes()


__all__ = ["total_ram_bytes"]
