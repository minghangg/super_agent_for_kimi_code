"""Pick the delivery action for one notice, and carry it out.

#190: a frame injected while the target session was busy was lost entirely - the
bus recorded ``ok:true``, the wire showed no frame. ``POST /prompts`` cannot join
a turn that is already running, so there are exactly two actions: join it
(``steer``) or start a new one (``send``). **There is no third action**: no
pending queue, no delivery read-back, no downgrade re-delivery - the user
rejected those betters in #187.

The module holds both halves, because they are one decision: :func:`choose` says
which transport may run, and :func:`deliver` runs it and maps the outcome onto
the notice ledger's states. The host supplies the transports, so this module
needs no config, no session object and no daemon.
"""
from __future__ import annotations

STEER = "steer"
SEND = "send"

#: What one steer reply means. Only ``NO_TURN`` justifies a plain send
#: afterwards, and only ``SUBMITTED`` forbids any retry - see :func:`outcome`.
STEERED = "steered"
NO_TURN = "no_turn"
SUBMITTED = "submitted"
FAILED = "failed"

#: ``tools/sess.py:72-75`` exit-code contract, copied tier by tier: every
#: consumer has to agree with it or one of them reads "may have delivered" as
#: "failed" and sends the same text twice.
SEND_RC_DELIVERED = 0
SEND_RC_UPSTREAM_REFUSED = 1
SEND_RC_BAD_ARGS = 2
SEND_RC_INDETERMINATE = (3, 5)
SEND_RC_RETIRED = 4


def choose(detail) -> str:
    """``STEER`` when a main turn is known to be running, else ``SEND``.

    ``activity`` is the 2.7 truth (``turn`` / ``background`` / ``idle``);
    ``main_turn_active`` and ``busy`` are the older pair. ``background`` means
    the **main** turn is free (only a background task runs), so a plain send is
    correct there - steering it would join nothing.

    Missing evidence is ``SEND``, not "assume busy": a steer with no active turn
    is rejected outright, and reading "unknown" as busy would turn a normal
    delivery into a failure the ledger cannot explain.
    """
    if not isinstance(detail, dict):
        return SEND
    activity = detail.get("activity")
    if activity is not None:
        return STEER if activity == "turn" else SEND
    active = detail.get("main_turn_active")
    if isinstance(active, bool):
        return STEER if active else SEND
    busy = detail.get("busy")
    if isinstance(busy, bool):
        # Pre-2.7 `busy` meant "a turn is running"; background did not exist.
        return STEER if busy else SEND
    return SEND


def outcome(res) -> tuple[str, str]:
    """``(state, reason)`` for one steer transport reply.

    Three outcomes, and the middle one is the load-bearing case: the 2.5.x
    fallback inside ``direct.steer`` **submits a prompt first** and steers it by
    id afterwards. When that second step fails the frame is already queued as a
    new turn - delivered late, but delivered. Calling it ``FAILED`` would retry
    it and put the same text in the session twice, so it is reported as
    ``SUBMITTED``: the caller must treat it like a send whose receipt is
    unknown, never like a miss.
    """
    ok, detail = _unpair(res)
    if ok:
        return STEERED, ""
    reason = _reason_of(detail)
    if "no active turn" in reason:
        return NO_TURN, reason
    if isinstance(detail, dict) and detail.get("prompt_id"):
        return SUBMITTED, (reason or "steer rejected after the prompt was queued")
    return FAILED, reason or "steer refused"


def deliver(session, text: str, info, *, send, steer, log=None,
            ) -> tuple[str, str, bool]:
    """Run the chosen action; return the ledger's ``(state, detail, unknown)``.

    ``info`` is the session object taken from the probe that just proved the
    target alive - the same probe, not a second one, so the decision and the
    liveness answer describe one instant.

    ``unknown`` is only ever ``True`` for "cannot tell", and that word has a
    precise meaning here: the notice ledger counts consecutive unknowns and
    stops at ``probe_unknown``. A *delivery* failure (the transport said no) is
    not that - it has a name and a reason, so it takes the total retry limit and
    finishes as ``undelivered``.
    """
    if choose(info) == STEER:
        return _by_steer(session, text, send=send, steer=steer, log=log)
    return _by_send(session, text, send=send)


def _by_steer(session, text, *, send, steer, log) -> tuple[str, str, bool]:
    """Join the running turn. Every miss keeps a name the ledger can show.

    ``no_turn`` is not a failure: the probe said a turn was running, the steer
    came back "no active turn", so that turn ended between the two calls and the
    frame entered nothing. Sending it now cannot double-deliver - that is
    precisely the "idle, send as usual" branch.
    """
    try:
        res = steer(session, text)
    except Exception as exc:  # noqa: BLE001  transport error = nothing landed this round
        return "retry_later", f"steer 异常 {type(exc).__name__}: {exc}", False
    state, why = outcome(res)
    if state == STEERED:
        return "delivered", "", False
    if state == NO_TURN:
        if log is not None:
            log(f"[supervisor-notice] {session[:14]}… 的 turn 已结束，改走 send：{why[:120]}")
        return _by_send(session, text, send=send)
    if state == SUBMITTED:
        return "indeterminate", f"steer 退回提交、已排队但未并入：{why[:160]}", False
    return "retry_later", f"steer 失败：{why[:160]}", False


def _by_send(session, text, *, send) -> tuple[str, str, bool]:
    """Start a new turn, mapping the exit code tier by tier."""
    try:
        res = send(session, text)
    except Exception as exc:  # noqa: BLE001  send error = nothing landed this round
        return "retry_later", f"send 异常 {type(exc).__name__}: {exc}", True
    rc, tail = _send_result(res)
    if rc == SEND_RC_DELIVERED:
        return "delivered", "", False
    if rc == SEND_RC_RETIRED:
        # The retired list refused it (``tools/sess.py:614-623``): not delivered.
        return "refused_retired", "send rc=4：退役清单拦截", False
    if rc == SEND_RC_BAD_ARGS:
        # Same arguments would fail again: not retryable.
        return "refused_payload", f"send rc=2：参数错，不可重试 {tail[:160]}", False
    if rc in SEND_RC_INDETERMINATE:
        # **Never resend**: may already have landed.
        return "indeterminate", (f"send rc={rc}：可能已投、按 sess.py 契约禁止重发 "
                                 f"{tail[:160]}"), False
    if rc == SEND_RC_UPSTREAM_REFUSED:
        return "retry_later", f"send rc=1：上游明确拒绝，可重试 {tail[:160]}", False
    # An unknown code is neither "delivered" nor "not delivered".
    return "indeterminate", f"send rc={rc}（契约外）：按不确定处理 {tail[:160]}", False


def _send_result(res) -> tuple[int, str]:
    """``(rc, tail)`` for the two reply shapes ``send_transport`` returns.

    ``seams.send_transport`` returns ``direct.send``'s ``(ok, detail)``; older
    transports returned a ``subprocess`` object. Both must work: accepting only
    the latter ``AttributeError``s every round (so the row is never marked sent
    and resends forever), and accepting only the former reads a failed tuple as
    ``rc=0`` (a silent false "delivered").
    """
    if isinstance(res, tuple):
        ok = bool(res[0]) if res else False
        detail = res[1] if len(res) > 1 else ""
        return (0 if ok else 1), str(detail or "").strip()[:160]
    rc = int(getattr(res, "returncode", 0) or 0)
    tail = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
    return rc, tail[:160]


def _unpair(res) -> tuple[bool, object]:
    if isinstance(res, tuple):
        return (bool(res[0]) if res else False), (res[1] if len(res) > 1 else "")
    return bool(res), ""


def _reason_of(detail) -> str:
    if isinstance(detail, dict):
        for key in ("err", "error", "reason"):
            value = detail.get(key)
            if value:
                return str(value)
        return str(detail)
    return str(detail or "")
