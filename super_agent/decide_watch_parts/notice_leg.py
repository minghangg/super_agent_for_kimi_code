"""The supervisor/project-PM notice leg: read the ledger, deliver, retry, report.

Moved out of :mod:`..decide_watch` under ``worker.md`` §3.1.1 (#190 QA P0-2): the
block was a closed loop - it owns one ledger, one last-state file and one
heartbeat - and it does not touch the collection cursor, the single-instance lock
or the delivery tick. Keeping it inline made ``decide_watch.py`` carry 278 lines
of a subject that has its own readers and its own failure modes.

What it guarantees, unchanged by the move:

* **at-most-once** comes from the event fingerprint, so a daemon restart or a
  replay never sends the same notice twice;
* ``retry_later`` is retried **from the ledger**, because ``/events`` only returns
  ``seq > since`` and the loop advances the cursor unconditionally - waiting for
  the event to come back waits forever;
* the ledger keeps the **whole** text, since a truncated retry sends half a
  sentence.

The host owns the paths, the log, the two transports, the probe and the heartbeat;
a second resolution here would let an isolated run reach production.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime

from . import notice_ledger as ledger

#: Host-owned names this module borrows. Forwarders resolve them against the host
#: module on every call, so ``mock.patch.object(decide_watch, "_probe_session")``
#: keeps reaching the moved code.
SEAM_NAMES = ("_path", "_state_root", "_cfg", "log", "_probe_session",
              "_event_post", "_write_hb", "_send", "_steer", "wss_bus",
              "retired_sids")

SUPERVISOR_NOTICE_EVENT = "event.agent.supervisor"
PM_NOTICE_EVENT = "event.agent.project_pm"
NOTICE_EVENT_TYPES = frozenset({SUPERVISOR_NOTICE_EVENT, PM_NOTICE_EVENT})
SUPERVISOR_FAILED_EVENT = "event.session.supervisor_delivery_failed"
SUPERVISOR_NOTICE_HEARTBEAT = "supervisor_notice"
NOTICE_RETRY_LIMIT = 3          # 连续这么多轮仍 unknown ⇒ probe_unknown 终态
NOTICE_RETRY_MAX_TOTAL = 20     # 总重试上限（任意原因）⇒ undelivered 终态
# 单次 `/events` 取多少条。**必须等于 daemon 的环容量**（`super_agent/wss_bus.py:97`
# `RING_SIZE = 5000`）：回退重扫靠 `since=0` 重拉整个环，写小了就等于只重扫环的
# 尾部，更早的未投事件永远拿不到，而 `since` 随后会跳到环尾 ⇒ 它们永不重扫。
# 服务端会 `min(limit, RING_SIZE)` 钳住，所以写大安全，写小才是缺陷。
NOTICE_FETCH_LIMIT = 5000
EXIT_NOTICE_UNREGISTERED = 12   # 心跳名未注册（启动即报错，绝不带病起跑）
_NOTICE_LAST_KEYS = ("last_ok_at", "last_ok_seq", "last_fail_at", "last_fail_state",
                     "last_fail_seq", "pending_indeterminate", "delta")

_HOST = None


def bind(host) -> None:
    """Install the host module whose names this one borrows. Idempotent.

    Binds the ledger half too: both modules resolve their paths through the same
    host, so one ``configure()`` in a test reaches both or neither.
    """
    global _HOST
    _HOST = host
    ledger.bind(host)
    from . import notice_attempt as attempt_mod
    attempt_mod.bind(host)


def _host_attr(name: str):
    if _HOST is None:
        raise RuntimeError(f"decide_watch_parts.notice_leg: 未 bind 宿主，拒绝猜 {name}")
    return getattr(_HOST, name)


def _path(name: str, filename: str):
    return _host_attr("_path")(name, filename)


def _state_root():
    return _host_attr("_state_root")()


def _cfg():
    return _host_attr("_cfg")()


def log(msg: str) -> None:
    return _host_attr("log")(msg)


def _probe_session(sid: str):
    return _host_attr("_probe_session")(sid)


def _event_post(path: str, body: dict, *, port: int = 0):
    return _host_attr("_event_post")(path, body, port=port)


def _write_hb(name: str, extra: dict | None = None) -> None:
    return _host_attr("_write_hb")(name, extra)


def _send(sid: str, text: str):
    return _host_attr("_send")(sid, text)


def _steer(sid: str, text: str):
    return _host_attr("_steer")(sid, text)


def wss_bus():
    return _host_attr("wss_bus")()


def retired_sids():
    return _host_attr("retired_sids")


def _notice_ledger_path():
    return ledger.ledger_path()


def _notice_last_path():
    return ledger.last_path()


def notice_fingerprint(ev: dict) -> str:
    """事件指纹：`sha1(seq|ts|type|md5(payload 规范 JSON))[:16]`。

    `sort_keys=True` 是硬要求：同一 payload 只要键序不同就该是同一条，
    否则 daemon 重启重扫会把「重放」当「新事件」再投一遍。
    """
    payload = ev.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    canon = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"))
    digest = hashlib.md5(canon.encode("utf-8")).hexdigest()
    raw = f"{int(ev.get('seq') or 0)}|{ev.get('ts')}|{ev.get('type')}|{digest}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _notice_rows() -> dict:
    return ledger.rows()


def _notice_append(row: dict) -> None:
    ledger.append(row)


def _notice_last_read() -> dict:
    return ledger.last_read(_NOTICE_LAST_KEYS)


def _notice_last_write(**fields) -> None:
    ledger.last_write(_NOTICE_LAST_KEYS, **fields)


# 探测与「单行投递尝试」搬到了 ``notice_attempt``：它们是一个闭环——判活、选动作、
# 执行、映射回台账状态，与调度（消费批次／重试／收尾）分开后两个文件都在 300 行内。
from .notice_attempt import _attempt_notice, _probe_notice_target  # noqa: F401


def _inject_notice_failure(row: dict, port: int, detail: str) -> None:
    """出声通道 a1：往 daemon 注入 `event.session.supervisor_delivery_failed`。

    复用 `_emit_supervisor_dead_event` 的同款调用；注入失败要**留一行日志**，
    否则事后看日志会以为「既没告警也没问题」。
    """
    try:
        body = {
            "type": "file",
            "event": SUPERVISOR_FAILED_EVENT,
            "payload": {
                "sid": row.get("sid"),
                "seq": row.get("seq"),
                "kind": row.get("kind"),
                "assignment": row.get("assignment"),
                "state": row.get("state"),
                "reason": str(detail or "")[:300],
                "checked_at": datetime.now().isoformat(timespec="seconds"),
            },
        }
        _event_post("/events/inject", body, port=port or wss_bus().PORT)
    except Exception as exc:  # noqa: BLE001
        log(f"[supervisor-notice] 事件腿不可用（daemon down：{type(exc).__name__}）"
            f"——日志那条腿已写，但 /healthz 看不到本次投递失败")


def _notice_row_from_event(ev: dict) -> dict:
    payload = ev.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    event_type = str(ev.get("type") or "")
    text = payload.get("text")
    text = text if isinstance(text, str) else ""
    if not text and event_type == PM_NOTICE_EVENT:
        text = (f"【QA 结论】{payload.get('project')}#{payload.get('issue')} "
                f"{payload.get('verdict')}，QA cid {payload.get('review_comment_id')}")
    return {
        "fp": notice_fingerprint(ev),
        "seq": int(ev.get("seq") or 0),
        "ts": ev.get("ts"),
        "sid": str(payload.get("sid") or payload.get("pm_sid") or ""),
        "kind": str(payload.get("kind") or
                    ("qa_review" if event_type == PM_NOTICE_EVENT else "close_ok")),
        "assignment": str(payload.get("assignment") or ""),
        "text": text,             # **完整正文**：重试要发全文
        "text_head": text[:100],  # 给人看的前缀，重试绝不用它
        "attempts": 0,
    }


def _run_notice_row(row: dict, *, dry: bool, port: int, rows: dict) -> str:
    state, detail, unknown = _attempt_notice(row, dry)
    attempts = int(row.get("attempts") or 0) + 1
    if state == "retry_later" and unknown and attempts >= NOTICE_RETRY_LIMIT:
        state = "probe_unknown"
        detail = f"连续 {attempts} 轮无法判定 ⇒ 终态，不再重试：{detail}"
    elif state == "retry_later" and attempts >= NOTICE_RETRY_MAX_TOTAL:
        # 原因明确的失败（如 rc=1 上游一直拒绝）也必须收敛：没有总上限就是每轮
        # 真发一次、永不终止；而 `retry_later` 只写日志、不出声 ⇒ 典型的「只上弦不响」。
        state = "undelivered"
        detail = (f"重试 {attempts} 轮仍失败（上限 {NOTICE_RETRY_MAX_TOTAL}）"
                  f"⇒ 终态，不再重试：{detail}")
    out = {**row, "state": state, "attempts": attempts,
           "detail": detail,
           "state_at": datetime.now().isoformat(timespec="seconds")}
    _notice_append(out)
    rows[row["fp"]] = out
    if state == "delivered":
        _notice_last_write(last_ok_at=out["state_at"], last_ok_seq=out["seq"])
        log(f"[supervisor-notice] 已投 seq={out['seq']} kind={out['kind']}"
            f" sid={str(out['sid'])[:14]}…")
    elif state != "retry_later":
        _notice_last_write(last_fail_at=out["state_at"], last_fail_state=state,
                           last_fail_seq=out["seq"])
        _inject_notice_failure(out, port, detail)
        log(f"[supervisor-notice] ⚠ seq={out['seq']} 终态 {state}：{detail}")
    else:
        log(f"[supervisor-notice] seq={out['seq']} 本轮未投（{detail}）"
            f"⇒ 存台账，第 {attempts}/{NOTICE_RETRY_MAX_TOTAL} 轮"
            f"（探测未知时 {NOTICE_RETRY_LIMIT} 轮即收敛）")
    return state


def handle_supervisor_notices(evs, now: float | None = None, *,
                              dry: bool = False, port: int = 0,
                              attempted: set | None = None) -> int:
    """消费本轮的 supervisor／project_pm 事件，返回实际投出的条数。

    指纹已在台账里 ⇒ 跳过（同 seq 重放、daemon 重启重扫都不重发）。
    `attempted` 是**本轮**已试过的指纹集合，与 `_retry_pending` 共用一个，
    这样一轮只算一轮（`NOTICE_RETRY_LIMIT` 数的是轮，不是调用次数）。
    **不要给它包 try**：腿异常必须冲出 `_loop`，否则「腿死而进程心跳照旧 ok」。
    """
    now = time.time() if now is None else now
    attempted = set() if attempted is None else attempted
    rows = _notice_rows()
    delivered = 0
    for ev in evs or []:
        if str(ev.get("type") or "") not in NOTICE_EVENT_TYPES:
            continue
        fp = notice_fingerprint(ev)
        if fp in rows:
            continue
        row = _notice_row_from_event(ev)
        if dry:
            log(f"[dry-run] 将投递 seq={row['seq']} kind={row['kind']}：{row['text'][:60]}")
            continue
        attempted.add(fp)
        if _run_notice_row(row, dry=dry, port=port, rows=rows) == "delivered":
            delivered += 1
    _notice_tick_tail(rows, delivered)
    return delivered


def _retry_pending(*, dry: bool = False, port: int = 0,
                   attempted: set | None = None) -> int:
    """台账驱动重试：取所有 `state == "retry_later"` 的行逐条重判并重投。

    `/events` 是排他的（只返回 `seq > since`）且 `_loop` 每轮无条件推进游标，
    所以**等事件重投等于永远等不到**——必须从台账里拿回完整 text 再发一次。

    `attempted` 里已有的指纹本轮跳过：同一进程轮里「消费＋重试」各试一次
    会偷偷把 3 轮折成 2 轮就升级。
    """
    attempted = set() if attempted is None else attempted
    rows = _notice_rows()
    delivered = 0
    for fp, row in list(rows.items()):
        if row.get("state") != "retry_later" or fp in attempted:
            continue
        if dry:
            log(f"[dry-run] 台账重试 seq={row.get('seq')}：{str(row.get('text'))[:60]}")
            continue
        attempted.add(fp)
        if _run_notice_row(row, dry=dry, port=port, rows=rows) == "delivered":
            delivered += 1
    _notice_tick_tail(rows, delivered)
    return delivered


def _notice_tick_tail(rows: dict, delivered: int) -> None:
    """收尾：pending_indeterminate 落 last.json（a2）＋ 腿心跳（a3）。"""
    pending = sum(1 for r in rows.values() if r.get("state") == "retry_later")
    # 终态 indeterminate（rc=3/5，可能已投）与「等重试」是两件事：前者已经不能再发，
    # 后者还会再试。心跳分两个计数，免得把「已定的悬案」误读成「还在排队」。
    stuck = sum(1 for r in rows.values() if r.get("state") == "indeterminate")
    failed = sum(1 for r in rows.values()
                 if str(r.get("state") or "").startswith("refused_")
                 or r.get("state") in ("undelivered", "probe_unknown"))
    last = _notice_last_read()
    _notice_last_write(pending_indeterminate=pending)
    # 未注册时 wss_bus 的 write_heartbeat 直接 return ⇒ 心跳文件不生成；
    # 那种情况已被 notice_registration_problem() 在启动时拦死。
    _write_hb(SUPERVISOR_NOTICE_HEARTBEAT, {
        "pending_indeterminate": pending, "indeterminate": stuck,
        "delivered": delivered, "failed": failed,
        "last_fail_state": last.get("last_fail_state"),
        "last_fail_seq": last.get("last_fail_seq")})


def notice_cursor_rollback(cursor_seq: int, daemon_seq: int) -> int | None:
    """游标超前 daemon ⇒ 回退。返回 `delta = cursor - daemon`，否则 None。

    判据用 `cursor > data["seq"]`，**不用 `oldest_seq`**：事件环不持久，重启后为 0。
    恢复动作在 `_loop` 里做：把 `since` 退回 0 做**全量重扫**——**不是**退到
    `daemon_seq`，那反而一条都取不到（`/events?since` 排他，窗口事件的 seq 恰好
    ≤ 现 daemon 的 `seq`）。重扫时已投的靠指纹判重不再发，未投的正好补上。
    只记 `delta` 不重扫＝把窗口内的事件永久丢掉。
    """
    if daemon_seq and int(cursor_seq) > int(daemon_seq):
        delta = int(cursor_seq) - int(daemon_seq)
        log(f"[supervisor-notice] ⚠ 游标回退：cursor={cursor_seq} > "
            f"daemon_seq={daemon_seq}（delta={delta}）——游标归零做全量重扫")
        _notice_last_write(delta=delta,
                           rollback_at=datetime.now().isoformat(timespec="seconds"))
        return delta
    return None
