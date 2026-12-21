"""The production AgentRuntime: Kimi Code, wrapping the functions that exist.

Why this file is a wrapper, not a client
----------------------------------------
``dispatch_cli`` already owns session creation, turns, waiting and profiles;
``console``/``direct`` own abort, archive and status. None of them is re-implemented
here. This module maps the protocol's eight verbs onto those call sites, so the
write side has **one** object to call and a second runtime has one shape to meet.

The mapping (also recorded in ``docs/architecture/runtimes.md``):

=================  ==========================================  =================
verb               wraps                                       notes
=================  ==========================================  =================
start_session      ``dispatch_cli.create_session``             empty prompt = create only
send               ``dispatch_cli.submit_prompt`` +           delivery ≠ completion
                   ``await_turn_start``
wait               ``dispatch_cli.wait_rounds``                timeout is a result
steer              ``direct.steer``                            folded into the turn
abort              ``direct.cancel_session``                   raises if nothing stopped
archive            ``direct.archive_session``                 verified read-back
status             ``direct.status``                           the three-way answer
profile            ``dispatch_cli.apply_profile``              only axis given
=================  ==========================================  =================

**The base URL and token are resolved once, by the same chain the CLI uses**
(``discover_base``/``read_token``), never assembled here: a runtime that built
its own ``http://127.0.0.1:<port>`` would be a second opinion about where Kimi
lives, which is exactly what this card is meant to prevent. ``base``/``token``
are injectable so a test can point at a stub transport.

Failure is loud
---------------
Every verb raises on failure: a create without an id, a send the server did not
accept, a wait that ran out of budget (as a dict with ``timed_out=True`` — a
timeout is an answer, not an error), an abort that stopped nothing, an archive
the read-back does not confirm. Nothing returns ``{}`` to mean "it worked".
"""
from __future__ import annotations

from . import Runtime

#: The verbs this runtime implements. Everything in ``RUNTIME_METHODS`` today;
#: the tuple is what :func:`super_agent.runtimes.check_runtime` can compare
#: against a future runtime's declared subset.
CAPABILITIES = ("start_session", "send", "wait", "steer", "abort", "archive",
                "status", "profile")


def _resolved_base():
    from .. import dispatch_cli

    return dispatch_cli.discover_base(dispatch_cli.read_token(), None)


def _resolved_token():
    from .. import dispatch_cli

    return dispatch_cli.read_token()


class KimiCodeRuntime:
    """``Runtime`` over the existing Kimi functions. Never a second HTTP client."""

    provider = "kimi_code"

    def __init__(self, *, base: str | None = None, token: str | None = None,
                 permission_mode: str = "", dry_run: bool = False) -> None:
        self._base = base
        self._token = token
        self.permission_mode = str(permission_mode or "")
        self.dry_run = bool(dry_run)
        self.capabilities = tuple(CAPABILITIES)

    # ------------------------------------------------------------ resolution
    def _endpoint(self) -> tuple[str, str]:
        """``(base, token)``: the injected pair, else the CLI's own discovery."""
        base = self._base if self._base is not None else _resolved_base()
        token = self._token if self._token is not None else _resolved_token()
        return str(base), str(token)

    # ------------------------------------------------------------- lifecycle
    def start_session(self, name: str, *, cwd: str, prompt: str = "") -> str:
        """Create a session; ``prompt`` non-empty sends the first turn.

        The warmup is **not** performed here: ``dispatch_cli.activate_session``
        owns the charter read and the beat markers, and folding it in would make
        "create" mean two different things depending on the caller. A caller
        that wants the warmup calls it explicitly, as ``dispatch_cli`` does.
        """
        from .. import dispatch_cli

        base, token = self._endpoint()
        sid = dispatch_cli.create_session(base, token, cwd, name)
        if not sid:
            raise RuntimeError("create_session 没有返回 sid")
        if prompt:
            self.send(sid, prompt)
        return str(sid)

    def send(self, sid: str, text: str) -> None:
        """Submit one turn and confirm it **started** (not merely queued)."""
        from .. import dispatch_cli

        base, token = self._endpoint()
        prev = dispatch_cli.current_ordinal(base, token, sid)
        pid, status = dispatch_cli.submit_prompt(base, token, sid, text)
        if not pid and status not in ("running", "queued"):
            raise RuntimeError(f"submit_prompt 未受理（status={status!r}）")
        dispatch_cli.await_turn_start(base, token, sid, prev,
                                      expect_prompt_id=pid)

    def wait(self, sid: str, *, timeout_s: float) -> dict:
        """``wait_rounds``'s dict; a timeout is returned, never raised.

        ``wait_rounds`` itself raises ``DispatchError`` when the budget runs
        out (it cannot tell "interaction blocked" from "slow"). This wrapper
        turns that into ``{"timed_out": True, ...}`` so the caller decides - the
        protocol requires a timeout to be a result.
        """
        from .. import dispatch_cli

        base, token = self._endpoint()
        try:
            result = dispatch_cli.wait_rounds(
                base, token, sid, timeout_s,
                permission_mode=self.permission_mode)
        except dispatch_cli.DispatchError as exc:
            if "timed out" in str(exc):
                return {"outcome": "", "timed_out": True, "activity": "turn",
                        "interactions_seen": [], "error": str(exc)}
            raise
        return dict(result)

    def steer(self, sid: str, text: str) -> None:
        """Fold text into the running turn; raise when there is nothing to steer."""
        from .. import direct

        ok, detail = direct.steer(sid, text)
        if not ok:
            raise RuntimeError(f"steer 未生效：{detail}")

    def abort(self, sid: str) -> None:
        """Stop the current turn; raise when nothing was stopped."""
        from .. import direct

        ok, detail = direct.cancel_session(sid)
        if not ok:
            raise RuntimeError(f"abort 未生效：{detail}")

    def archive(self, sid: str) -> None:
        """Archive; ``direct.archive_session`` already verifies ``results[].ok``."""
        from .. import direct

        ok, detail = direct.archive_session(sid)
        if not ok:
            raise RuntimeError(f"archive 未生效：{detail}")

    def status(self, sid: str) -> dict:
        """The three-way status; an empty answer is refused, not returned."""
        from .. import direct

        out = direct.status(sid)
        if not isinstance(out, dict) or not out:
            raise RuntimeError(f"status 没有回答（session {sid}）")
        return out

    def profile(self, sid: str, *, model: str = "", effort: str = "",
                permission: str = "") -> dict:
        """Change only the axes named; an empty call is a refusal, not a no-op."""
        from .. import dispatch_cli

        config: dict = {}
        if model:
            config["model"] = model
        if effort:
            config["effort"] = effort
        if permission:
            config["permission_mode"] = permission
        if not config:
            raise ValueError("profile 至少给一个轴（model/effort/permission）")
        base, token = self._endpoint()
        return dispatch_cli.apply_profile(base, token, sid, config)


#: The one production runtime, registered by ``runtimes.__init__``.
RUNTIME = KimiCodeRuntime

#: The protocol class is imported for the type checker and as a shape reminder;
#: it is not used at runtime (``isinstance`` against a Protocol raises by design).
_ = Runtime

__all__ = ["CAPABILITIES", "RUNTIME", "KimiCodeRuntime"]
