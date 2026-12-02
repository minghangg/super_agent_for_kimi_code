"""Finishing a split: publish the archive, then empty the live file.

Why this module exists (ISS-160 QA 新-1)
---------------------------------------
Splitting the ledger is "copy the live file to its month's archive, then empty
the live file". Between those two statements another process can append — the
workbench importer writes through ``workbench_config_write`` and does not take
:class:`super_agent.ledger_lock.LedgerLock` — and a blind truncate would cut
that row away **silently**. Silence is the part that makes this worse than the
rename failure it replaced: a rename at least raised.

So the live file is read **again** immediately before truncating:

* equal to what was archived → nothing arrived, truncate;
* starts with it → the difference is exactly the rows that arrived; append them
  to the archive, then compare again;
* does not start with it → the file was rewritten by someone else; refuse and
  leave it alone.

The loop is bounded: a peer that keeps writing past :data:`RETRIES` is stuck,
and stopping with an error is the honest answer.

Rollback on failure (ISS-160 QA 新-a)
------------------------------------
The loop appends the rows it sees arriving **as it goes**, and the archive is
written before the loop starts. When the swap gives up, neither of those may
stay: the live file is still whole, so an archive holding the same rows puts
them on disk twice — "history is not lost" was true and the row count grew from
3 to 17. A failed swap therefore leaves the **archive exactly as it found it**,
including removing the file it created. If even that fails, the error says the
two files may overlap and that a human must look before the next split.

It lives outside ``ledger_split`` because that module is about *where* a row
goes (naming, archives, months) and this one is about *when it is safe to empty
a file*. Together they crossed the 300 logic-line target.
"""
from __future__ import annotations

import os
from pathlib import Path

#: How many times the file is re-read before giving up. Five is generous for a
#: window that is normally microseconds wide; past it, the peer is stuck.
RETRIES = 5


class SwapRefused(RuntimeError):
    """The live file changed in a way that makes truncating it destructive."""


def swap(live, target) -> dict:
    """Move ``live`` into ``target`` and empty ``live``.

    Every failure restores ``target`` to its state on entry and then re-raises:
    a split that did not happen must leave no row in two places.

    **A live file whose last line has no newline is completed first** (#172).
    Appending is byte appending: without that terminator a row that arrives
    inside the window is glued onto the previous row, and both files now hold
    one unparsable line where there were two good ones. The added byte goes to
    the **archive only** -- the live file is not rewritten before the swap, so a
    refused swap still leaves it exactly as it was -- and the returned
    ``{"newline_added": bool}`` is the record the caller reports.
    """
    live, target = Path(live), Path(target)
    existed = target.is_file()
    size = target.stat().st_size if existed else 0
    try:
        payload = live.read_bytes()
        added = bool(payload) and not payload.endswith(b"\n")
        archive = payload + b"\n" if added else payload
        target.write_bytes(archive)
        written = target.stat().st_size
        if written != len(archive):
            raise SwapRefused(
                f"归档写入不完整：{target.name} 应 {len(archive)} 字节，实为 {written}；"
                f"当月文件未截断，历史未丢")
        _drain(live, payload, archive, target)
    except BaseException as exc:
        problem = _restore(target, existed, size)
        if problem:
            raise SwapRefused(f"{exc}；且{problem}") from None
        raise
    return {"newline_added": added}


def _drain(live: Path, payload: bytes, archive: bytes, target: Path) -> None:
    """Truncate ``live`` once it provably holds exactly ``payload``.

    ``payload`` is what the live file held when it was copied; ``archive`` is the
    same bytes plus the terminator this swap added, so the window's rows are
    appended **after** a newline instead of into the last row.
    """
    for _attempt in range(RETRIES):
        current = live.read_bytes()
        if current == payload:
            with open(live, "w", encoding="utf-8", newline="\n"):
                pass                  # the rows live in the archive now
            return
        if not current.startswith(payload):
            raise SwapRefused(
                f"归档与当月文件不再同源：{live.name} 不以已归档字节开头，拒绝截断"
                f"（历史未丢，{target.name} 的 {len(archive)} 字节仍在）")
        added = current[len(payload):]
        with open(target, "ab") as fh:
            fh.write(added)           # the rows that arrived mid-split
        payload += added
    raise SwapRefused(
        f"切分期间 {live.name} 持续被写入，{RETRIES} 次之后仍未稳定；"
        f"当月文件未截断，已归档的 {len(payload)} 字节随归档一起回退，历史未丢")


def _restore(target: Path, existed: bool, size: int) -> str:
    """Put ``target`` back the way it was; ``""`` when that worked.

    An archive this swap created is **removed**, not truncated to zero: a
    zero-byte ``ledger-YYYY-MM.jsonl`` would take the name, and the next split
    would file the same month under ``-2`` — the duplicate the rollback is
    there to prevent.
    """
    try:
        if not existed:
            if target.exists():
                target.unlink()
            return ""
        if target.stat().st_size > size:
            os.truncate(target, size)
        return ""
    except OSError as exc:
        return (f"归档 {target.name} 回退失败（{type(exc).__name__}: {exc}），"
                f"可能只剩 {size} 字节前的旧内容；归档与当月文件可能重叠，"
                f"下次切分前需人工核对")
