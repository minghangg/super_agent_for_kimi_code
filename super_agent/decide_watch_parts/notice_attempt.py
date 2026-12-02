"""Probe one session and attempt one ledger row: the per-row decision loop.

Split from :mod:`notice_leg` under ``worker.md`` §3.1 (#190 QA P0-2 second pass):
"is the target alive", "which action may run", "what did it return", "which ledger
state does that mean" is one closed chain. The scheduler - consume a batch, retry
from the ledger, write a heartbeat - shares nothing with it, so the two halves sit
in two files and each stays under the 300-line target.

The retired gate is deliberately **here and not in the transports**: the send
channel goes through ``sess.py send``, whose gate is inside that script (rc=4),
while steer talks to the session API directly and never passes it. One gate in
front of both is the only arrangement where "retired" means the same thing on
both channels (#190 QA P0-1).
"""
from __future__ import annotations

import json
import time

from . import delivery_action as action_mod

_HOST = None
#: ``{(状态根, sid): (读数时刻, (理由, 故障))}``。见 :func:`_retired_reason`。
_RETIRED_CACHE: dict = {}
#: 缓存有效期。取「一轮长轮询」的量级：一轮内重复读同一份清单没有新信息，
#: 而跨轮重读保证「刚退役」最多迟到一轮。
_RETIRED_TTL_S = 5.0



def bind(host) -> None:
    """Install the host module whose names this one borrows. Idempotent."""
    global _HOST
    _HOST = host


def _host_attr(name: str):
    if _HOST is None:
        raise RuntimeError(f"decide_watch_parts.notice_attempt: 未 bind 宿主，拒绝猜 {name}")
    return getattr(_HOST, name)


def log(msg: str) -> None:
    return _host_attr("log")(msg)


def _probe_session(sid: str):
    return _host_attr("_probe_session")(sid)


def _state_root():
    return _host_attr("_state_root")()


def _send(sid: str, text: str):
    return _host_attr("_send")(sid, text)


def retired_sids():
    """宿主提供的退役清单模块（生产是 `super_agent.retired_sids`）。"""
    return _host_attr("retired_sids")


def _steer(sid: str, text: str):
    """并入当前 turn。宿主只有一个投递入口，通道用参数区分。

    两条通道的装配校验写在同一处（``decide_watch._send`` 的 ``channel``），
    否则其中一条会退回「猜实现」——那正是 P0-1 的形态。
    """
    return _host_attr("_send")(sid, text, channel="steer")


def _retired_reason(sid: str) -> tuple[str, str]:
    """``(拒绝理由, 清单故障)`` —— 完整复用 `retired_sids.check_detail`。

    **判据一行都不重写**（安全面两份必漂移，漂移的那份就是放行路径）；值缓存的
    就是 `check_detail` 的原样答案。

    缓存键是 ``(root, sid)``，**不是 root**：按根缓存会让同一批里第二个 sid
    读到第一个 sid 的答案——实测「先查正常 sid 再查退役 sid ⇒ 退役 sid 放行」
    （#190 r2 QA P0-B）。这是 fail-open，且台账写着 `delivered`，从结果上看不出
    闸在工作。键带上 sid 之后，缓存只回答「这个 sid 刚才查过什么」，不回答
    「这个根下谁都安全」。

    为什么要缓存：`check_detail` 每次 ~148ms（`resolve_root` 重走
    `config.load`），而这条腿一次要投几十上百帧——实测 402 帧从 1s 涨到 22s。
    `_RETIRED_TTL_S` 只是让「刚退役」最多迟到这么久，不改变判据。
    """
    root = str(_state_root())
    key = (root, str(sid or ""))
    now = time.monotonic()
    entry = _RETIRED_CACHE.get(key)
    if entry and now - entry[0] < _RETIRED_TTL_S:
        return entry[1]
    answer = retired_sids().check_detail(sid, root)
    _RETIRED_CACHE[key] = (now, answer)
    return answer


def _probe_notice_target(sid: str) -> tuple[bool | None, str, dict]:
    """三态探测，**查不到 ≠ 死了**：`exists is None` 一律 unknown（走 retry_later）。

    探针异常也只降成 unknown：一次网络抖动不该把通知判死。这层 catch 只包**单次探测**，
    不是新腿的业务 try（业务异常必须冲出 `_loop`，否则腿死了而进程心跳照旧 ok）。

    第三个返回值是会话对象本身（可能是 `{}`）：#190 要用它的 `activity` 挑投递动作，
    而再探一次既多花一次往返、又可能读到不同的时刻。

    探针的两种形态都接受：`(exists, detail)` 是契约，而 `launcher_parts.seams`
    返回的是 `(info, error)` —— 那里第一个元素就是会话对象。只按前者解包会把
    dict 当 `exists=True`、把 `info` 读成空串，于是 busy 分支在 `launcher run`
    上永远不生效（#190 QA P1-4）。
    """
    try:
        exists, detail = _probe_session(sid)
    except Exception as exc:  # noqa: BLE001
        return None, f"probe 异常 {type(exc).__name__}: {exc}", {}
    if isinstance(exists, dict):
        # `(info, error)` 形态：存在性写在 info 里，错误串在第二格。
        info = exists
        problem = detail if isinstance(detail, str) else ""
        if not info:
            return None, problem or "无法判定目标会话", {}
        if info.get("archived"):
            return False, "会话已归档（archived=True）", info
        return True, "", info
    info = detail if isinstance(detail, dict) else {}
    if exists is None:
        why = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)[:200]
        return None, why or "无法判定目标会话", info
    if exists is False:
        return False, "会话不存在（probe=False）", info
    if info.get("archived"):
        return False, "会话已归档（archived=True）", info
    return True, "", info


def _attempt_notice(row: dict, dry: bool) -> tuple[str, str, bool]:
    """尝试投递一行台账，返回 `(state, detail, unknown)`。**绝不使用事件外层 sid**。

    `send` 的退出码按 `tools/sess.py:72-75` 逐档映射（见 `delivery_action`）：
    `0`→delivered、`1`→retry_later、`2`→refused_payload、`3|5`→indeterminate、
    `4`→refused_retired。**rc=3/5 绝不重试**：契约写着「可能已投」。

    第三个返回值 `unknown` 只为 `retry_later` 服务：只有「**无法判定**」才该在
    连续 N 轮后升级成 `probe_unknown`。`rc=1` 是**原因明确**的上游拒绝，它也待重试，
    但把它算进 probe 未知会让台账把「对方说不行」记成「我们看不清」。
    """
    sid = str(row.get("sid") or "")
    text = str(row.get("text") or "")
    if not sid.strip() or not text.strip():
        return "refused_payload", "payload 缺 sid/text（事件外层 sid 恒为 file，绝不用它）", False
    exists, why, info = _probe_notice_target(sid)
    if exists is None:
        return "retry_later", why, True          # 探测无法判定
    if exists is False:
        return "refused_archived", why, False
    if dry:
        log(f"[dry-run] 将投递给 {sid[:14]}…：{text[:60]}")
        return "delivered", "(dry-run 未真发)", False
    # #190：投递动作二选一（busy ⇒ 并进当前 turn，idle ⇒ 照常发）。判据取自
    # **同一次探测**的会话对象，不重探。退役闸在 `deliver()` 入口、两条通道共用
    # 一道：send 的闸在 `sess.py send` 里（rc=4），steer 直连会话 API 从不经过它。
    retired_reason, list_problem = _retired_reason(sid)
    if list_problem:
        log(f"[supervisor-notice] 退役清单读不懂（{list_problem}）；按 fail-closed 拒投")
        return "refused_retired", retired_reason, False
    return action_mod.deliver(sid, text, info, send=_send, steer=_steer,
                              log=log, retired=retired_reason)
