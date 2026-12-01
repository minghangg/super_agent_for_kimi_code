"""Finishing a split: truncate the live file, or refuse when a row arrived.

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

It lives outside ``ledger_split`` because that module is about *where* a row
goes (naming, archives, months) and this one is about *when it is safe to empty
a file*. Together they crossed the 300 logic-line target.
"""
from __future__ import annotations

from pathlib import Path

#: How many times the file is re-read before giving up. Five is generous for a
#: window that is normally microseconds wide; past it, the peer is stuck.
RETRIES = 5


class SwapRefused(RuntimeError):
    """The live file changed in a way that makes truncating it destructive."""



def truncate_verified(live, payload: bytes, target) -> None:
    """Empty ``live`` only once it provably holds exactly ``payload``.

    ``target`` is the archive that already holds ``payload``; rows that arrive
    during the window are appended to it, so the family never loses a line.
    Raises :class:`SwapRefused` when the live file no longer starts with the
    archived bytes, and when :data:`RETRIES` is exhausted.
    """
    live, target = Path(live), Path(target)
    for _attempt in range(RETRIES):
        current = live.read_bytes()
        if current == payload:
            with open(live, "w", encoding="utf-8", newline="\n"):
                pass                  # the rows live in the archive now
            return
        if not current.startswith(payload):
            raise SwapRefused(
                f"归档与当月文件不再同源：{live.name} 不以已归档字节开头，拒绝截断"
                f"（历史未丢，{target.name} 的 {len(payload)} 字节仍在）")
        added = current[len(payload):]
        with open(target, "ab") as fh:
            fh.write(added)           # the rows that arrived mid-split
        payload += added
    raise SwapRefused(
        f"切分期间 {live.name} 持续被写入，{RETRIES} 次之后仍未稳定；"
        f"已归档 {len(payload)} 字节，当月文件未截断，历史未丢")
