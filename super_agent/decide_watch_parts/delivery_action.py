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


class SteerUnconfigured(RuntimeError):
    """No steer transport was assembled.

    A named failure rather than a bare ``RuntimeError``: the caller has to tell
    "this deployment cannot steer" from "the steer call failed". The first one is
    a ``retry_later`` with a reason that names the missing injection - it is not
    a probe unknown, and it must never be answered by sending the frame twice.
    """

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

    **Both reply shapes go through :func:`send_result`**, the same one the send
    branch uses. A subprocess reply (``sess.py steer``) carries its verdict in
    ``returncode``; a ``(ok, detail)`` tuple carries it in the first element.
    Reading only the tuple turned ``rc=1``/``rc=2`` into ``ok=True`` - a failed
    steer reported as delivered, which is the exact defect this ticket exists to
    remove, reproduced on the other channel.

    Three outcomes, and the middle one is the load-bearing case: the 2.5.x
    fallback inside ``direct.steer`` **submits a prompt first** and steers it by
    id afterwards. When that second step fails the frame is already queued as a
    new turn - delivered late, but delivered. Calling it ``FAILED`` would retry
    it and put the same text in the session twice, so it is reported as
    ``SUBMITTED``: the caller must treat it like a send whose receipt is
    unknown, never like a miss.
    """
    rc, tail = send_result(res)
    if rc == SEND_RC_DELIVERED:
        return STEERED, ""
    if _is_no_turn(res, rc):
        return NO_TURN, tail
    if _has_prompt_id(res):
        return SUBMITTED, tail or "steer rejected after the prompt was queued"
    return FAILED, tail or "steer refused"


#: 「没有 active turn」的两种写法。`direct.steer` 返回英文 `err`；`sess.py steer`
#: 打印中文提示。**判据不能只看截断后的 tail**：`send_result` 压到 160 字符，
#: 中文提示在前的形态会把中间的英文标记整段截掉。
_NO_TURN_MARKERS = ("no active turn", "没有 active turn", "没有正在跑的轮次")


def _is_no_turn(res, rc: int) -> bool:
    """这一条 steer 是否「turn 已结束」——唯一的可改走 send 的失败。

    `sess.py steer` 对「无 active turn」用退出码 2（与参数错同档，见
    `console.py:cmd_steer` 的注释：409 在 Windows 上被截成 153，脚本不便判读）。
    但 rc=2 **也可能真的是参数错**，两种都必须能分辨：只有文本里出现「没有
    active turn」才算 no_turn。文本不可读时才退回按码判——那种情况下改走 send
    的代价是多一轮消息，比把这一轮永久卡在 retry 里小。
    """
    text = _raw_tail(res)
    if text.strip():
        return any(marker in text for marker in _NO_TURN_MARKERS)
    return rc == SEND_RC_BAD_ARGS


def _raw_tail(res) -> str:
    """回执的**完整**文本：子进程的 ``stderr``/``stdout``，或 tuple 的第二格。"""
    if isinstance(res, tuple):
        detail = res[1] if len(res) > 1 else ""
        if isinstance(detail, dict):
            return " ".join(str(detail.get(k) or "") for k in ("err", "error", "reason"))
        return "" if detail is None else str(detail)
    return (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "")


def _has_prompt_id(res) -> bool:
    """Did the transport return a prompt id, i.e. queue a prompt before failing?"""
    if isinstance(res, tuple):
        return isinstance(res[1] if len(res) > 1 else None, dict) and bool(
            res[1].get("prompt_id"))
    return False


def deliver(session, text: str, info, *, send, steer, log=None,
            retired: str = "") -> tuple[str, str, bool]:
    """Run the chosen action; return the ledger's ``(state, detail, unknown)``.

    ``info`` is the session object taken from the probe that just proved the
    target alive - the same probe, not a second one, so the decision and the
    liveness answer describe one instant.

    ``retired`` is :func:`super_agent.retired_sids.check_detail`'s refusal reason
    for this sid, resolved by the host. **The retired gate lives here, in front of
    both transports**, because the two channels reach the server differently: the
    send transport is ``sess.py send``, whose gate is inside that script (rc=4),
    while steer talks to the session API directly and never passes it. Leaving
    the gate on one channel refused a retired sid on send and woke it on steer.

    ``unknown`` is only ever ``True`` for "cannot tell", and that word has a
    precise meaning here: the notice ledger counts consecutive unknowns and
    stops at ``probe_unknown``. A *delivery* failure (the transport said no) is
    not that - it has a name and a reason, so it takes the total retry limit and
    finishes as ``undelivered``.
    """
    if retired:
        return "refused_retired", retired, False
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
    except SteerUnconfigured as exc:
        # 装配缺失**不是**投递失败的重试理由，但也不能静默：落 retry_later 让
        # 台账与心跳都看得见「这一路投不出去、原因是什么」。``unknown=False``：
        # 我们知道原因，不是「看不清」。
        return "retry_later", f"steer 未装配：{exc}", False
    except Exception as exc:  # noqa: BLE001  transport error = nothing landed this round
        # ``unknown=False``: the transport said no. It is a *delivery* failure, not
        # "cannot tell", so it takes the total retry limit instead of converging to
        # ``probe_unknown`` in three rounds under a name that blames the probe.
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
        # ``unknown=False`` for the same reason as the steer branch above: a
        # transport that timed out told us *this round failed*, not that the
        # session's state is unknowable. ``unknown=True`` here used to stop at
        # ``probe_unknown`` after three rounds - a delivery failure filed under
        # the probe's name, with 17 of its 20 retries taken away.
        return "retry_later", f"send 异常 {type(exc).__name__}: {exc}", False
    rc, tail = send_result(res)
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


def send_result(res) -> tuple[int, str]:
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
