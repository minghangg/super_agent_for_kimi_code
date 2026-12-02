"""The first message a freshly created session receives.

Why this module exists (#191)
-----------------------------
The wording sat inside ``dispatch_cli`` next to the session-creation flow, and
that module is one of the ones the size gate refuses to let grow. Two facts
decided the move: the message is a pure string built from a list of paths (no
session, no HTTP, no state), and the layered rule tree needs the message to
*authorise following pointers* -- a change to the wording, not to the transport.

The three sentences
-------------------
``Do not use any other tool`` used to ban exactly the chained read a layered
tree needs: of 448 recorded warm-ups, 236 read two files and stopped. It is
gone. ``Do not run any command`` stays -- the warm-up is a read, not a run.
"""
from __future__ import annotations

import os

#: Inert ping used when there is nothing to read. Its job is to complete one
#: trivial turn so the session is "activated" before the real task is submitted.
#: The wording must stay inert: an open-ended phrase is treated as a real
#: instruction and can make the agent read AGENTS.md and run project sync work
#: for ~50s, polluting the session.
WARMUP_PROMPT = (
    "Reply with exactly: ping. Do not call any tools. "
    "Do not read files. Do not run commands."
)

#: The sentence that lets a reader follow a layer's pointer to the next layer.
FOLLOW_POINTERS = ("These files may point to further files; read those too "
                   "before replying.")


def _as_list(files: list[str]) -> str:
    """``a and b`` for two, ``a, b and c`` beyond that -- one Read, one sentence."""
    if len(files) == 1:
        return files[0]
    if len(files) == 2:
        return f"{files[0]} and {files[1]}"
    return ", ".join(files[:-1]) + " and " + files[-1]


def read_message(files, name: str = "") -> str:
    """The read instruction for these files, or ``""`` when none of them exist.

    ``files`` is an ordered list of candidates; ``""`` entries and paths that are
    not files are skipped, so a caller can pass the fixed four-layer list
    without filtering. Paths are handed over with forward slashes: the reader is
    an agent, and a Windows separator in an instruction is noise.

    ``name`` is appended when given. The engine reads the session key out of the
    conversation (``<!-- session: <键名> -->``), so a session that is never told
    its own key cannot sign anything.
    """
    chosen = [str(f).replace(os.sep, "/") for f in files or () if f and os.path.isfile(f)]
    if not chosen:
        return ""
    # 权限限定到「那一次 Read」（2026-11-11 修正：原句"Only read X"与 "Do not call
    # any tools"互相矛盾——read 本身就是 tool 调用）。
    text = (f"Read {_as_list(chosen)} with the Read tool. "
            "Reply with exactly: Read done. "
            f"{FOLLOW_POINTERS} "
            "Do not run any command.")
    if name:
        text += f" 你的会话键名：{name}（发 comment 时用 --session-key 带上）"
    return text


def ping(name: str = "") -> str:
    """The idle fallback, with the session key appended when known."""
    return f"{WARMUP_PROMPT} 你的会话键名：{name}" if name else WARMUP_PROMPT


__all__ = ["FOLLOW_POINTERS", "WARMUP_PROMPT", "ping", "read_message"]
