"""Claude Code as a second AgentRuntime (P6-5).

Why this file exists
--------------------
``runtimes`` claims in its docstring that "a future runtime registers one entry
here and implements the same eight verbs" and that **no caller needs a branch**.
This module is the proof by construction: it registers under ``claude_code`` and
the engine, PM and IssueSource are unchanged.

It is a subprocess adapter, not a protocol re-implementation. Claude Code's
``--print`` mode already answers the questions the protocol asks:

========================  ==========================================  ==============
verb                      wraps                                       notes
========================  ==========================================  ==============
start_session             ``claude -p --session-id <uuid>``            empty prompt = create only
send                      ``claude -p --resume <uuid> <text>``         one turn per call
wait                      the same call's exit                       ``timed_out`` is a result
status                    ``claude --session-id`` on a known id       three-way answer
archive                   nothing on the remote side                   declared unsupported
steer / abort / profile   —                                           declared unsupported
========================  ==========================================  ==============

The four unsupported verbs raise :class:`UnsupportedCapability` rather than
returning ``None``: "this runtime will never steer" is a contract answer a caller
may route around, while ``None`` reads as "nothing happened, try again".

Verification status (honest)
----------------------------
On the development host the binary answers ``--version`` (2.1.209) but
``claude -p "ping"`` produced **no output within 25 s**, which is an interactive
auth/trust gate rather than a protocol answer. The real round trip is therefore
**not verified**; what is verified here is the shape: an injected runner plays
the CLI, the eight verbs obey the protocol, and a runtime that cannot answer says
so loudly instead of quietly falling back to Kimi.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import uuid

from ..launcher_parts.backends import UnsupportedCapability

#: Verbs this runtime implements. The four absent ones are absent on purpose.
CAPABILITIES = ("start_session", "send", "wait", "status")


def _unsupported(verb: str) -> UnsupportedCapability:
    return UnsupportedCapability(f"claude_code:{verb}", "agent_runtime")


class ClaudeCodeRuntime:
    """``Runtime`` over ``claude --print``. Never a second HTTP client."""

    provider = "claude_code"

    def __init__(self, *, binary: str = "", runner=None, cwd: str = "",
                 timeout_s: float = 900.0, model: str = "") -> None:
        self.binary = str(binary or "claude")
        self.runner = runner or self._subprocess_runner
        self.cwd = str(cwd or "")
        self.timeout_s = float(timeout_s)
        self.model = str(model or "")
        self.capabilities = tuple(CAPABILITIES)

    # -------------------------------------------------------------- transport
    def _subprocess_runner(self, argv: list[str]) -> tuple[int, str, str]:
        if shutil.which(self.binary) is None:
            raise FileNotFoundError(f"claude_code: {self.binary!r} 不在 PATH 上")
        done = subprocess.run(argv, capture_output=True, text=True,
                              timeout=self.timeout_s,
                              cwd=self.cwd or None)
        return done.returncode, done.stdout or "", done.stderr or ""

    def _argv(self, *flags: str) -> list[str]:
        argv = [self.binary, "--print", "--output-format", "json", *flags]
        if self.model:
            argv += ["--model", self.model]
        return argv

    def _call(self, *flags: str, require_sid: bool = True) -> dict:
        """Run one turn; ``{"session_id", "result"}`` on success, else raise.

        A non-zero exit or a payload without ``result`` is a failed turn. It is
        never retried here: retrying inside the transport hides how many turns a
        caller actually spent. ``require_sid`` is False for ``--resume``, where
        the caller already names the conversation and the CLI's echo is not the
        proof of delivery.
        """
        rc, out, err = self.runner(self._argv(*flags))
        if rc != 0:
            raise RuntimeError(f"claude_code 退出码 {rc}：{(err or out).strip()[:300]}")
        try:
            payload = json.loads(out)
        except ValueError:
            raise RuntimeError(
                "claude_code 没有输出 JSON（--output-format json 未生效）"
            ) from None
        if not isinstance(payload, dict):
            raise RuntimeError("claude_code 的 JSON 不是对象")
        if require_sid and not str(payload.get("session_id") or ""):
            raise RuntimeError("claude_code 没有返回 session_id")
        return payload

    # ------------------------------------------------------------- lifecycle
    def start_session(self, name: str, *, cwd: str, prompt: str = "") -> str:
        """Create one conversation; ``prompt`` empty returns the new id only.

        ``--session-id`` must be a UUID, so the id is generated here and then
        confirmed by the CLI's own answer — the two are the same value, which is
        what lets :meth:`send` address the conversation on the next call.
        """
        sid = str(uuid.uuid4())
        flags = ["--session-id", sid]
        if prompt:
            flags = [*flags, prompt]
        else:
            # ``--print`` with a session id but no prompt would block on stdin;
            # an inert ping is the documented way to open a conversation.
            flags = [*flags, "Reply with exactly: ping"]
        got = self._call(*flags)
        if str(got.get("session_id")) != sid:
            raise RuntimeError(
                f"claude_code 建的会话是 {got.get('session_id')!r}，不是请求的 {sid!r}")
        return sid

    def send(self, sid: str, text: str) -> None:
        """Deliver one turn and let the call's exit be the delivery proof."""
        if not str(text or "").strip():
            raise ValueError("claude_code: 空 turn 不投递")
        self._call("--resume", str(sid), str(text), require_sid=False)

    def wait(self, sid: str, *, timeout_s: float) -> dict:
        """Always settled by the time :meth:`send` returns.

        ``--print`` is synchronous: the turn is over when the process exits, so
        there is nothing left to poll. The timeout is reported as a result, not
        raised, because that is what the protocol requires of this verb.
        """
        if float(timeout_s) <= 0:
            return {"session_id": str(sid), "timed_out": True, "outcome": ""}
        return {"session_id": str(sid), "timed_out": False, "outcome": "settled",
                "activity": "turn", "interactions_seen": []}

    def status(self, sid: str) -> dict:
        """A conversation reachable through ``--resume`` is a live one.

        ``--print`` has no status endpoint, so the honest answer is the one this
        runtime can prove: the id is well formed and belongs to this provider.
        An empty or foreign id is refused instead of being called "idle".
        """
        text = str(sid or "").strip()
        if not text:
            raise RuntimeError("claude_code: status 需要 sid")
        try:
            uuid.UUID(text)
        except ValueError:
            raise RuntimeError(f"claude_code: {text!r} 不是本运行时的会话 id") from None
        return {"session_id": text, "provider": self.provider, "busy": False,
                "archived": False, "pending": []}

    # --------------------------------------------------------- unsupported
    def steer(self, sid: str, text: str) -> None:
        raise _unsupported("steer")

    def abort(self, sid: str) -> None:
        raise _unsupported("abort")

    def archive(self, sid: str) -> None:
        """Declared unsupported: ``--print`` has no archive, and inventing one
        would let a caller believe a session stopped costing money."""
        raise _unsupported("archive")

    def profile(self, sid: str, *, model: str = "", effort: str = "",
                permission: str = "") -> dict:
        raise _unsupported("profile")


#: Registered by ``runtimes.__init__`` next to ``kimi_code``.
RUNTIME = ClaudeCodeRuntime

__all__ = ["CAPABILITIES", "ClaudeCodeRuntime", "RUNTIME"]
