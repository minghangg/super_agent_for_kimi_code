"""Injectable decision/delivery watch port (ISS-25 item 7).

The workbench implementation is preserved verbatim as a legacy script. This
package port keeps the same state machine, cursor, lock, delivery rules and
self-test. Every private dependency is supplied by the caller through
``DecideWatchConfig``: state root, individual files, event/heartbeat bridge,
session probing, recipients, send transport, health/alarm modules and the
autostart spec.

The self-test's assertions live in :mod:`super_agent.decide_watch_selftest`
(P4-7-C); ``self_test`` here is the only entry and forwards to it.

With no injection the module reports a parameter error or an explicit WARN;
it never guesses a production root and never imports a workbench module.

Usage:
    python -m super_agent.decide_watch --self-test
    configure(DecideWatchConfig(...))
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from . import autostart as autostart
from . import ledger_split, platform_parts, sessionkeys
from . import retired_sids as retired_sids
from . import session_health as health_mod
from .decide_watch_parts import delivery_action as _action
from .platform_parts import filelock


@dataclass(frozen=True)
class DecideWatchConfig:
    """Caller-supplied boundary. None means not injected, never guessed."""

    state_root: Path | None = None
    workspace_root: Path | None = None
    sessions_path: Path | None = None
    cursor_path: Path | None = None
    log_path: Path | None = None
    lock_path: Path | None = None
    health_state_path: Path | None = None
    delivery_state_path: Path | None = None
    delivery_stats_path: Path | None = None
    delivery_log_path: Path | None = None
    undelivered_path: Path | None = None
    bind_path: Path | None = None
    ledger_path: Path | None = None
    supervisor_notice_ledger_path: Path | None = None
    supervisor_notice_last_path: Path | None = None
    session_script: Path | None = None
    supervisor_key: str = "supervisor"
    # 保留的注入面（#72 P2-1）：无读取点，但 lwa 薄壳按名传，删字段即 TypeError。
    alarm_state_file: str = "session_alarm_state.json"
    event_source: object | None = None
    heartbeat: object | None = None
    inject_event: object | None = None
    ps_json: object | None = None
    windowless_python: object | None = None
    probe_session: object | None = None
    # ISS-69: liveness settings override. None = read config.DEFAULTS["engine"].
    liveness: object | None = None
    liveness_state_path: Path | None = None
    # ISS-69 rework: explicit engine config file. When set, the liveness keys and
    # the supervisor recipient are read through ``super_agent.config.load``, the
    # same surface the engine uses - so "configured in the workbench engine.json
    # means it takes effect" is actually true. None = DEFAULTS only.
    config_path: Path | None = None
    # Session keys tried in order when neither `supervisor_sid` nor an explicit
    # argument resolves. The default is the public role name only: a private key
    # belongs in the untracked overlay or `engine.supervisor_keys`, never here.
    supervisor_keys: tuple = ("supervisor",)
    send_transport: object | None = None
    # #190: the other half of the delivery choice. ``None`` falls back to the
    # package's own client (``direct.steer``), the same client ``send_transport``
    # wraps in production; a test injects a recorder instead.
    steer_transport: object | None = None
    # 保留的注入面（#72 P2-1）：`_load_alarm_module` 与其 `session_alarm` 导入已
    # 删除（唯一调用点是①/③级收件人降级腿）。这两个字段**不能删**——lwa 薄壳按名
    # 传 `alarm_state_file`，少一个字段即 `TypeError`。字段在、无读取点，是已知的
    # 死面；再次接线前先读 `resolve_recipients`（收单收件人只有项目 PM）。
    alarm_module: object | None = None
    health_module: object | None = None
    autostart_name: str = "DecisionWatch"
    startup_script: Path | None = None
    startup_workdir: Path | None = None
    autostart_spec: object | None = None
    self_test_root: Path | None = None
    fixture_sessions_path: Path | None = None
    fixture_bind_path: Path | None = None
    fixture_ledger_path: Path | None = None


DEFAULT_CONFIG = DecideWatchConfig()
_LAST_HEALTH_STATE = ""
DELIVERY_SINK = None


def configure(config: DecideWatchConfig | None = None, **overrides) -> DecideWatchConfig:
    global DEFAULT_CONFIG
    base = config or DEFAULT_CONFIG
    if overrides:
        base = replace(base, **overrides)
    DEFAULT_CONFIG = base
    return base


def missing_injections(config: DecideWatchConfig | None = None) -> list[str]:
    cfg = config or DEFAULT_CONFIG
    required = ("state_root", "workspace_root", "event_source", "heartbeat",
                "inject_event", "ps_json", "windowless_python", "probe_session",
                "send_transport", "session_script")
    return [n for n in required if getattr(cfg, n) is None]


def self_check() -> int:
    missing = missing_injections()
    if missing:
        print("decide_watch: 未注入 " + ", ".join(missing), file=sys.stderr)
        return 2
    print("decide_watch: 注入完整")
    return 0


def _cfg() -> DecideWatchConfig:
    return DEFAULT_CONFIG


def _state_root() -> Path:
    cfg = _cfg()
    if cfg.state_root is None:
        raise RuntimeError("未注入 state_root，拒绝静默连生产")
    return Path(cfg.state_root).expanduser()


def _workspace_root() -> Path:
    cfg = _cfg()
    if cfg.workspace_root is None:
        raise RuntimeError("未注入 workspace_root，拒绝静默连生产")
    return Path(cfg.workspace_root).expanduser()


def _path(name: str, filename: str) -> Path:
    cfg = _cfg()
    value = getattr(cfg, name)
    if value is not None:
        return Path(value).expanduser()
    return _state_root() / filename


SESSIONS = lambda: _path("sessions_path", "sessions.json")
CURSOR = lambda: _path("cursor_path", "decide_watch_cursor.json")
LOG = lambda: _path("log_path", "decision_watch.log")
LOCK = lambda: _path("lock_path", "decide_watch.lock")
BASE = _workspace_root
STATE_DIR = _state_root


def _delivery_log_path() -> Path:
    return _path("delivery_log_path", "delivery_watch.log")


def _delivery_state_path() -> Path:
    return _path("delivery_state_path", "delivery_watch_state.json")


def _delivery_paths() -> dict:
    return {
        "state": _delivery_state_path(),
        "stats": _path("delivery_stats_path", "delivery_watch_stats.jsonl"),
        "log": _delivery_log_path(),
        "undelivered": _path("undelivered_path", "delivery_undelivered.log"),
        "sessions": SESSIONS(),
        "bind": _path("bind_path", "issue_sessions.json"),
        "ledger": _path("ledger_path", "ledger.jsonl"),
    }


def AUTOSTART_NAME() -> str:
    return _cfg().autostart_name


def wss_bus():
    cfg = _cfg()
    if cfg.event_source is None:
        raise RuntimeError("未注入 event_source，拒绝静默连生产")
    return cfg.event_source


def _event_get(path: str, *, timeout: float, port: int = 0):
    return wss_bus().bus_get(path, timeout=timeout, port=port)


def _event_health(port: int = 0):
    return wss_bus().bus_health(port=port)


def _event_post(path: str, body: dict, *, port: int = 0):
    cfg = _cfg()
    if cfg.inject_event is None:
        raise RuntimeError("未注入 inject_event，拒绝静默连生产")
    return cfg.inject_event(path, body, port=port)


def _write_heartbeat(name: str, extra: dict | None = None) -> None:
    cfg = _cfg()
    if cfg.heartbeat is None:
        print("decide_watch: 未注入心跳 callable（heartbeat）", flush=True)
        return
    cfg.heartbeat(name, extra)


def _ps_bridge(script: str, timeout: float = 60.0):
    cfg = _cfg()
    if cfg.ps_json is None:
        raise RuntimeError("未注入 PowerShell 桥接（ps_json）")
    return cfg.ps_json(script, timeout)


def _windowless():
    cfg = _cfg()
    if cfg.windowless_python is None:
        raise RuntimeError("未注入 windowless_python")
    return cfg.windowless_python()


def _send(sid: str, text: str, *, timeout: float = 60.0, channel: str = "send"):
    """投递通道：`channel="send"` 开新轮，`"steer"` 并进当前 turn。

    **两条通道都不落到「猜实现」。** 未装配 send 是启动错误（`missing_injections`
    列它）；未装配 steer 则是一条**可分辨的投递失败**：抛 `SteerUnconfigured`，
    由 `delivery_action` 记成 `retry_later` ＋原因（#190 r3 P0-A）。

    为什么不回落到 `direct.steer`：那条路径不经过 `sess.py` 的退役／归档闸，也没过
    bus 门面的三态 journal —— 「没装配」就等价于「直连生产」。

    为什么不阻断启动：`steer_transport` 不在 `missing_injections` 的必需项里——装配方
    漏装它时，只有这一路投递该失败并留痕，收单与拍板不该跟着一起停摆。
    """
    cfg = _cfg()
    if channel == "steer":
        if cfg.steer_transport is None:
            raise SteerUnconfigured(
                "未注入 steer_transport：busy 目标的帧无法并入当前 turn"
                "（拒绝回落 direct.steer —— 它绕过退役/归档闸与 bus 门面）")
        return cfg.steer_transport(sid, text)
    if cfg.send_transport is None:
        raise RuntimeError("未注入 send_transport，拒绝静默连生产")
    return cfg.send_transport(sid, text, timeout=timeout)


#: ``send_transport``／``steer_transport`` 的两种回执形态 → ``(rc, tail)``。
#: **只有这一份实现**（#190 QA P1-3）：两份逐字相同的副本会在下一次修其中一个时
#: 漂移，而漂移的后果就是把失败读成 `rc=0`。
_send_result = _action.send_result
#: 未装配 steer 通道时抛的具名异常（`_send(channel="steer")`）。
SteerUnconfigured = _action.SteerUnconfigured


def _probe_session(sid: str):
    probe = _cfg().probe_session
    if probe is None:
        return None, "未注入会话探测函数（probe_session）"
    return probe(sid)


HANDOFF_EVENT = "event.file.handoff_created"
DECIDE_EVENT = "event.file.pm_decide_changed"
WATCH_TYPES = {HANDOFF_EVENT, DECIDE_EVENT}

MAX_AGE_S = 1800          # 超过这么久的事件不再通知（防重放历史）
BACKOFF_MIN, BACKOFF_MAX = 1.0, 30.0


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%F %T')} [DECIDE] {msg}"
    print(line, flush=True)
    try:
        STATE_DIR().mkdir(parents=True, exist_ok=True)
        with LOG().open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _session_value(data: dict, key_name: str) -> str:
    """从 `sessions.json` 取一个键指向的 sid（认 `{id}`／`{session}`／裸串三种写法）。

    `"null"` 与空串一律当没命中：现网 `supervisor` 键**存在但值是 null**，
    把它的字符串形式当 sid 就是「投给一个叫 null 的会话」——比空串更糟。
    """
    entry = data.get(str(key_name))
    if isinstance(entry, dict):
        found = str(entry.get("id") or entry.get("session") or "")
    else:
        found = str(entry or "")
    found = found.strip()
    return "" if found in ("", "null", "None") else found


def supervisor_sid(explicit: str = "") -> str:
    """主管会话 id，每轮现读（§7.0f：id 会换血，不写死）。

    ISS-69 返工 P0-①：上一版**只认** `sessions.json` 的 `supervisor` 键。现网那个
    键是 null、真名在别处，于是返回空串，例外帧投给 `""` 直接消失。

    解析链（按序命中即停，每轮现算、不缓存）：
      ① 显式入参（`--supervisor`，测试与救场用）；
      ② `engine.supervisor_sid`（`new_workbench/engine.json` 的现网值）；
      ③ **配置面** `DecideWatchConfig.supervisor_key`——部署方在组装配置时把收件人
         键名注入到这里，这是本仓**现成**的收件人配置面，不该再另起一个；
      ④ `sessions.json["supervisor"]`（公开角色名，新工作台的常规写法）；
      ⑤ 兜底 `supervisor_keys` 依次查（缺省只有公开角色名）。

    本文件**不带任何私有身份字面量**（`test_decide_watch.py` 的 InjectionBoundary
    钉死这一条）：真名一律由配置面／overlay 注入。
    """
    if explicit:
        return explicit
    engine_cfg = _engine_config().get("engine") or {}
    configured = str(engine_cfg.get("supervisor_sid") or "").strip()
    if configured:
        return configured
    try:
        data = json.loads(SESSIONS().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    # ③ 配置面的键名（lwa 薄壳注入；缺省值就是公开角色名，不构成私有字面量）
    plane_key = str(_cfg().supervisor_key or "").strip()
    if plane_key:
        found = _session_value(data, plane_key)
        if found:
            return found
    # ④ 公开角色名
    found = _session_value(data, "supervisor")
    if found:
        return found
    # ⑤ 兜底键表
    keys = engine_cfg.get("supervisor_keys") or list(_cfg().supervisor_keys)
    if not isinstance(keys, (list, tuple)):
        keys = [keys]
    ordered: list = []
    for name in list(keys) + list(_cfg().supervisor_keys):
        text_ = str(name or "").strip()
        if text_ and text_ not in ordered:
            ordered.append(text_)
    for key_name in ordered:
        found = _session_value(data, key_name)
        if found:
            return found
    return ""


def load_cursor() -> dict:
    try:
        d = json.loads(CURSOR().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cursor(seq: int, boot_id: str) -> None:
    try:
        CURSOR().parent.mkdir(parents=True, exist_ok=True)
        CURSOR().write_text(json.dumps({"seq": int(seq), "boot_id": boot_id,
                                      "updated": datetime.now().isoformat(timespec="seconds")},
                                     ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log(f"游标写盘失败（不影响本进程）：{exc}")


def _pid_alive(pid: int) -> bool:
    """pid 是否活着。转发到平台层（#201 批 1）：本模块曾与另外四份各写一遍。

    保留这个名字是有意的：``tests/test_decide_watch.py:234`` 直接
    ``mock.patch.object(dw, "_pid_alive", ...)``，换名字会让那些 patch 静默失效。
    """
    return platform_parts.process_alive(pid)


def _cmdline_of(pid: int) -> str:
    """取进程命令行（用于确认这个 pid 真的是 decide_watch，而不是 pid 复用）。

    与 ``pidlock`` 的两级回退不同，这里只要一个问题：能取到就取，取不到返回
    空串——调用方只在 ``cmd`` 非空时才据此否定旧实例，所以空串是「不知道」，
    不是「不是」。
    """
    if platform_parts.is_windows():
        return platform_parts.cim_cmdline(pid) or ""
    return platform_parts.proc_cmdline(pid) or ""


_LOCK_HANDLE = None


def _os_lock(fh, *, unlock: bool = False) -> None:
    """取/放本进程的字节锁。转发到平台层；``seek`` 也在那边做。"""
    if unlock:
        filelock.release(fh)
    else:
        filelock.acquire(fh)


def _close_lock_handle(fh) -> None:
    try:
        _os_lock(fh, unlock=True)
    except OSError:
        pass
    fh.close()


def acquire_lock(force: bool = False) -> tuple[bool, str]:
    """Hold an OS-level lock for the process lifetime, then publish its owner."""
    global _LOCK_HANDLE
    if _LOCK_HANDLE is not None:
        return True, ""
    try:
        STATE_DIR().mkdir(parents=True, exist_ok=True)
        fh = LOCK().open("a+b")
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        _os_lock(fh)
    except OSError as exc:
        try:
            fh.close()
        except (UnboundLocalError, OSError):
            pass
        msg = f"单实例锁已被另一进程持有或不可写（{exc}）⇒ 拒绝启动，避免同一事件双发"
        if force:
            log(f"[lock] --force 越过单实例锁：{msg}")
            return True, ""
        print(f"[decide_watch] {msg}", file=sys.stderr)
        log(f"[lock] {msg}")
        return False, msg

    try:
        fh.seek(0)
        rec = json.loads(fh.read().decode("utf-8", "replace").strip("\0") or "{}")
        if not isinstance(rec, dict):
            rec = {}
    except ValueError:
        rec = {}
    pid = int(rec.get("pid") or 0)
    cmd = _cmdline_of(pid) if _pid_alive(pid) else ""
    if cmd and "decide_watch" in cmd:
        msg = (f"已有实例 pid={pid} 在跑（started_at={rec.get('started_at')}）"
               f"⇒ 拒绝启动，避免同一事件双发")
        if not force:
            _close_lock_handle(fh)
            print(f"[decide_watch] {msg}", file=sys.stderr)
            log(f"[lock] {msg}")
            return False, msg
        log(f"[lock] --force 越过旧实例登记：{msg}")
    try:
        body = json.dumps({
            "pid": os.getpid(), "started_at": datetime.now().isoformat(timespec="seconds"),
            "boot_id": str((_event_health(wss_bus().PORT) or {}).get("boot_id") or ""),
        }, ensure_ascii=False).encode("utf-8")
        fh.seek(0)
        fh.truncate()
        fh.write(body)
        fh.flush()
    except OSError as exc:
        _close_lock_handle(fh)
        msg = f"写单实例锁失败（{exc}）⇒ 拒绝启动"
        log(f"[lock] {msg}")
        return False, msg
    _LOCK_HANDLE = fh
    return True, ""


def release_lock() -> None:
    """Release only this process's OS lock and remove only its own record."""
    global _LOCK_HANDLE
    fh = _LOCK_HANDLE
    _LOCK_HANDLE = None
    try:
        if fh is not None:
            fh.seek(0)
            rec = json.loads(fh.read().decode("utf-8", "replace").strip("\0") or "{}")
        else:
            rec = json.loads(LOCK().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    if fh is not None:
        _close_lock_handle(fh)
    try:
        if int(rec.get("pid") or 0) == os.getpid():
            LOCK().unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


_LAST_SUPERVISOR_STATE = ""


def _state_file() -> Path:
    """跨进程的去重状态文件（与 STATE_DIR 同步，便于隔离测试）。"""
    return _path("health_state_path", "supervisor_health_state.json")


def _last_state_read() -> str:
    """上一轮 supervisor 状态：**优先读状态文件**（跨进程/跨重启都有效）。

    issue #16 退修 P2-4：原实现只在进程内存里记 `_LAST_SUPERVISOR_STATE`，
    `--once` 每轮都是新进程 ⇒ 每轮都认为「状态变了」⇒ 每轮发一条事件。
    """
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8"))
        return str(d.get("state") or "")
    except (OSError, ValueError):
        return ""


def _last_state_write(st: str, sid: str = "") -> None:
    try:
        _path("health_state_path", "supervisor_health_state.json").parent.mkdir(parents=True, exist_ok=True)
        target = _state_file()
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"state": st, "last_state": st, "sid": sid,
                                   "ts": time.time()}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, _state_file())
    except OSError:
        pass


def check_supervisor_health(port: int = 0) -> dict:
    """supervisor 键健康核（issue #16）：dead/unknown 走**双通道**告警。

    通道①：写本消费者日志（`decision_watch.log`），一条话说清「send to the supervisor key would be lost」。
    通道②：往 daemon 发一个 `event.session.supervisor_key_dead` 事件（复用 `/events` 面），
            这样 `/healthz` 与 注入观察端 都能看到，不依赖有人去翻日志。

    **绝不 send 给失效收件人本人**——那条腿已经坏了；谁把它「优化」成发同一收件人，
    就等于把告警也扔进黑洞。
    `ok` 恢复后写一条恢复日志，告警状态自动消失（不保留粘滞标志）。
    """
    global _LAST_SUPERVISOR_STATE
    probe = _cfg().probe_session
    if probe is None:
        log("[supervisor-health] probe_session not injected")
        return {"state": "unknown", "reason": "probe_missing"}
    hm = _cfg().health_module or health_mod
    res = hm.check_key(_cfg().supervisor_key,
                       sessions=str(SESSIONS()) if SESSIONS().is_file() else "",
                       probe=probe)
    st = res.get("state")
    prev = _last_state_read() or _LAST_SUPERVISOR_STATE      # 文件优先（跨进程），内存兜底
    _LAST_SUPERVISOR_STATE = st
    _last_state_write(st, str(res.get("sid") or ""))

    if st == "ok":
        if prev and prev != "ok":
            log(f"[supervisor-health] supervisor 键已恢复：{res.get('sid')} 活着且未归档")
        return res

    if st in ("dead", "missing", "invalid"):
        # 日志与**事件**都按状态去重（issue #16 退修 P2-4：上一版事件不去重，
        # 接上消费者后会每 20s 重复发一条，把事件环刷满）。
        # 状态没变 ⇒ 两条腿都不重复；状态变化或恢复 ⇒ 再发。
        if prev != st:
            log(f"[supervisor-health] ⚠ supervisor 键={res.get('sid') or '（空）'}，"
                f"状态={st}，**send to the supervisor key would be lost**：{res.get('reason')}")
            _emit_supervisor_dead_event(res, port)
        return res

    # unknown：只记一次「无法判定」，不当 dead
    if prev != "unknown":
        log(f"[supervisor-health] supervisor 键无法判定（{res.get('reason')}）——不告警、不当 dead")
    return res


def _emit_supervisor_dead_event(res: dict, port: int) -> None:
    """往 daemon 发事件（失败**记一条明确日志**，不静默跳过 —— issue #16 退修 P1-3）。

    daemon 挂了就是「事件腿不可用」，必须在日志里说清：否则事后看日志会以为
    「既没告警也没问题」，而真相是「告警发不出去」。
    """
    try:
        body = {
            "type": "file",
            "event": "event.session.supervisor_key_dead",
            "payload": {
                "key": res.get("key"),
                "old_sid": res.get("sid"),
                "state": res.get("state"),
                "reason": str(res.get("reason") or "")[:300],
                "checked_at": datetime.now().isoformat(timespec="seconds"),
                "effect": "send to the supervisor key would be lost（收件人不存在）",
            },
        }
        _event_post("/events/inject", body, port=port or wss_bus().PORT)
    except Exception as exc:  # noqa: BLE001
        log(f"[supervisor-health] 事件腿不可用（daemon down：{type(exc).__name__}）"
            f"——日志那条腿已写，但 /healthz 与 注入观察端 看不到本次告警")


def notify(rsid: str, text: str, dry: bool) -> bool:
    """发一条提醒；`dry` 只打印。返回是否成功。"""
    if dry:
        log(f"[dry-run] 将发给 {rsid or '<无 supervisor>'}: {text}")
        return True
    if not rsid:
        log("无 supervisor 会话 id（state/sessions.json 没有 supervisor 键），通知丢弃")
        return False
    try:
        r = _send(rsid, text)
    except Exception as exc:  # noqa: BLE001
        log(f"send 失败：{type(exc).__name__}: {exc}")
        return False
    rc, tail = _send_result(r)
    if rc != 0:
        log(f"send 失败 rc={rc}：{tail}")
        return False
    log(f"已通知 supervisor {rsid[:14]}…：{text[:60]}")
    return True


def describe(ev: dict) -> str:
    """把事件翻成给主管的一句提醒（**只放元数据**，不带正文）。"""
    p = ev.get("payload") or {}
    t = ev.get("type") or ""
    if t == HANDOFF_EVENT:
        return (f"【拍板哨】新交接档 {p.get('name')}（role={p.get('role')}）："
                f"{p.get('path')}。请查收并执行交接。")
    if t == DECIDE_EVENT:
        return (f"【拍板哨】state/pm/{p.get('project')}.md 的「待拍板」段有变化"
                f"（md5={str(p.get('md5'))[:8]}…）。请尽快裁定（按注入的处置选项），别让用户再等。")
    return f"【拍板哨】{t} {json.dumps(p, ensure_ascii=False)[:160]}"


def fetch_events(since: int, wait: float, port: int) -> dict | None:
    """`/events?since=&wait=` 长轮询；daemon 不可用返回 None。

    `limit` 必须覆盖整个环：`since=0` 的回退重扫若只取 200 条，环里更早的
    未投事件永远拿不到，而随后 `since` 会被推到环尾（`_loop`）⇒ 它们永不重扫。
    """
    try:
        return _event_get(f"/events?since={int(since)}&wait={wait}"
                          f"&limit={NOTICE_FETCH_LIMIT}",
                          timeout=wait + 10, port=port)
    except Exception as exc:  # noqa: BLE001
        log(f"/events 取数失败：{type(exc).__name__}: {exc}")
        return None


def health(port: int) -> dict | None:
    try:
        return _event_health(port=port)
    except Exception:  # noqa: BLE001
        return None


def handle(events: list[dict], rsid: str, dry: bool, max_age: float) -> int:
    """处理一批事件，返回「实际通知条数」。"""
    n = 0
    now = time.time()
    for ev in events:
        if (ev.get("type") or "") not in WATCH_TYPES:
            continue
        age = now - float(ev.get("ts") or 0)
        if max_age and age > max_age:
            log(f"跳过过期事件 seq={ev.get('seq')}（{int(age)}s 前，超过 {int(max_age)}s 上限）")
            continue
        if notify(rsid, describe(ev), dry):
            n += 1
    return n


# --------------------------------------------------------------------- 主管投递哨（ISS-55）
# `event.agent.supervisor` 与 `event.agent.project_pm` 的**投递消费端**搬到了
# ``decide_watch_parts.notice_leg``（#190 QA P0-2）：它是一条自闭环的腿，只拥有
# 一个台账、一个 last.json 和一条心跳，不碰收单游标、单实例锁和收单 tick。
# 这里保留同名转发，因为测试与 ``launcher_parts.c2`` 按名字访问它们。
from .decide_watch_parts import notice_leg as _notice   # noqa: E402
from .decide_watch_parts.notice_leg import (             # noqa: E402,F401
    EXIT_NOTICE_UNREGISTERED, NOTICE_EVENT_TYPES, NOTICE_FETCH_LIMIT,
    NOTICE_RETRY_LIMIT, NOTICE_RETRY_MAX_TOTAL, PM_NOTICE_EVENT,
    SUPERVISOR_FAILED_EVENT, SUPERVISOR_NOTICE_EVENT,
    SUPERVISOR_NOTICE_HEARTBEAT, handle_supervisor_notices,
    notice_cursor_rollback, notice_fingerprint, _notice_append, _notice_last_path,
    _notice_last_read, _notice_last_write, _notice_rows, _probe_notice_target,
    _retry_pending, _run_notice_row, _attempt_notice)


# 把宿主交给搬走的腿。**在两个模块都 import 完之后**调用（文件末尾），否则会读到
# 尚未定义的 ``_path``／``log``／``_send``。
_notice.bind(sys.modules[__name__])


# --------------------------------------------------------------------- 活性网（ISS-69 / E61）
# 整张活性网搬到了 ``decide_watch_parts.liveness``（#138 边改边打扫）：它只回答
# 「绑定的 worker/QA 还活着吗」，不碰收单游标、单实例锁和投递哨台账，是一个边界清晰
# 的独立职责。这里保留同名转发，是因为测试与 ``launcher_parts.c2`` 按名字访问它们。
from .decide_watch_parts import liveness as _lv           # noqa: E402
from .decide_watch_parts.liveness import (                # noqa: E402,F401
    LIVENESS_BUSY, LIVENESS_DEFAULT_INTERVAL_S, LIVENESS_DEFAULT_ROUNDS,
    LIVENESS_IDLE, LIVENESS_KIND, LIVENESS_ROLES, LIVENESS_UNKNOWN,
    WORKER_LIVENESS_EVENT, _as_count, _engine_config, _engine_config_path,
    _liveness_settings, _liveness_state_write, probe_liveness,
    worker_liveness_tick)


def _bind_liveness() -> None:
    """Hand the moved module its host seams. Called at the end of this file.

    Deferred to module end on purpose: ``_path``, ``log``, ``_as_stamp`` and the
    rest are defined further down, and binding at the import statement above would
    read names that do not exist yet.
    """
    _lv.bind(sys.modules[__name__])


def _as_stamp(value, default: float) -> float:
    """时间戳兜底：转不动就用本轮 `now`（等待时长算 0，不抛）。"""
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _issue_of(thread: str) -> int | None:
    tail = str(thread).rsplit("#", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return None


def _extra_guardian_names() -> dict:
    """事件源没有 `guardian_thresholds()` 时的兜底：直接读同语义的注册文件。"""
    try:
        data = json.loads((_state_root() / "guardian_extra.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _guardian_extra_hint() -> str:
    """The registration file of the root **in force**, not a hard-coded old one.

    The message used to name ``state/guardian_extra.json`` no matter which root
    this process ran against; after the move to ``new_workbench/data/`` that
    pointed operators at a file the running process never reads (#138 P2-1).
    """
    try:
        return str(_state_root() / "guardian_extra.json")
    except RuntimeError:
        return "<state root>/guardian_extra.json"


def notice_registration_problem() -> str:
    """启动断言：心跳名是否已注册。返回 ``""`` 表示已注册。

    未注册时 `write_heartbeat` 直接 return ⇒ 心跳文件不生成 ⇒ `_guardian_summary()`
    只遍历注册表里的名字 ⇒ `/healthz` 里连 `missing` 都不报，整条腿彻底不可见。

    **返回值只描述事实与修法，不描述动作**（#138 P2-1）。两个调用方对同一个缺失
    采取不同处置：`main()` 拒绝启动，launcher 的收单腿降级继续并在运行时补注册。
    旧文案在尾部写死「拒绝启动」，于是降级后的那条 WARN 自己说自己拒绝启动，且把
    注册路径写死成旧 root 的 `state/`（新 root 是 `new_workbench/data/`）。
    """
    name = SUPERVISOR_NOTICE_HEARTBEAT
    fn = getattr(_cfg().event_source, "guardian_thresholds", None)
    try:
        names = fn() if callable(fn) else _extra_guardian_names()
    except Exception as exc:  # noqa: BLE001
        return f"读心跳注册表失败（{type(exc).__name__}: {exc}）⇒ 无法确认 {name!r} 可见"
    if isinstance(names, dict) and name in names:
        return ""
    return (f"心跳名 {name!r} 未注册（guardian_thresholds 里没有它）⇒ 该腿心跳不会生成、"
            f"/healthz 里连 missing 都不报；请在 {_guardian_extra_hint()} 注册")


# --------------------------------------------------------------------- 收单事件化（issue #15 第一笔）
# 信号源＝the injected ledger file 增量读（字节 offset ＋ 半行缓冲）；消费者＝本进程 `_loop()` 每轮
# 调 `delivery_tick()`。**不动 wss_bus 事件核心**：只往 `/events/inject` 投一条可观测事件，
# `WATCH_TYPES` 一行不改（避免自己消费自己造成双发）。
#
# 状态文件 `delivery_watch_state.json` 必带 `baseline_established`：缺它／读失败／offset<=0／
# 文件缩水 ⇒ **一律重建基线（推 EOF）**，绝不按 offset=0 回放历史（那会重演 2026-11-07 11:08
# 那次「5 个真 PM 同时被刷」的事故）。
DELIVERY_EVENT = "event.delivery_ready"
DELIVERY_HEARTBEAT_S = 600.0        # 每 10 分钟一行心跳（第一笔只保证「可查」，「会叫」在第二笔）
# 收单三层结构（ISS-83，方案 v4）：① skey 证据去重 → ② 首条立即发、其后 W 秒内追加合并
# → ③ 熔断 DELIVERY_MAX_PER_DAY。旧的「冷却窗」与「第 2 次起延后 30 分钟」两条条件已删除：
# 它们让同单第二条既不发也不汇总，第二条要等 30 分钟才有一条迟到的汇总。
DELIVERY_BURST_WINDOW_S = 300.0     # 首条之后多少秒内的追加合并成一条汇总（红线 ≤300）
BURST_LIST_MAX = 50                 # 汇总正文最多列 50 个 cid，其余给 ledger 行区间
DELIVERY_SEEN_DAYS = 7              # 精确键保留窗口
# 当日 nudge > N ⇒ **只停该单**。ISS-99 把 3 改成 8；2026-11-29 用户裁丙改为 20。
# 为什么再放宽：熔断按「单」计数，而多里程碑长单每个里程碑至少两次交付
# （初版 + 返修），一天走五段就是 10+ 次。#81 当日第 9 次触发熔断，把 M3 的
# 交付提醒（cid 7248436712）停到次日，PM 因此 80 分钟没被唤醒。20 给足
# 多里程碑单的余量，同时仍能拦住真正的刷屏——任何单一天 20 条提醒都不正常。
DELIVERY_MAX_PER_DAY = 20
DELIVERY_PENDING_MAX = 200          # 已升级的 pending 只保留最近 200 条
DELIVERY_ESCALATE_S = 3600.0        # 1h 内无 pm 收据 ⇒ 升级
DELIVERY_PENDING_CHECK_S = 60.0     # 收据/汇总/升级的检查节流
EXIT_FIXTURE_INVALID = 6            # 夹具前置校验失败（--send-mode 的 unknown 预留给 8，勿混）
EXIT_SEND_MODE_UNKNOWN = 8         # --send-mode 无法判定（issue #18 本体，预留位正式启用）
EXIT_SELFTEST_FAILED = 7            # --self-test 有用例失败
EXIT_LOCKED = 2                     # 已有实例在跑（与老址 tools/decide_watch_legacy.py 同值）
DELIVERY_SINK = None                # 自检用：非 None 时只记录不发送（生产恒 None）

# --------------------------------------------------------------------------------------
# 三道夹具闸（issue #15 第一笔退修 U1）住在 :mod:`decide_watch_parts.gates`。
# 2026-11-07 14:17 的事故与「默认通、显式断」的语义见该模块 docstring；名字在这里
# 保持可调，因为 `main()` 与自检都按名寻址，workbench 也一样。
from . import envelope_unknown
from .decide_watch_parts import breaker_ledger as _breaker_ledger
from .decide_watch_parts import calendar as _calendar
from .decide_watch_parts import gates as _gates
from .decide_watch_parts import self_rows as _rows
from .decide_watch_parts import state as _state_part
from .decide_watch_parts import titles as _titles

DELIVERY_FAKE_PREFIX = _gates.DELIVERY_FAKE_PREFIX
gate_fixture = _gates.fixture
gate_sink = _gates.sink
gate_allow_send = _gates.allow_send
gate_check = _gates.check
_fake_sid = _gates.fake_sid
gate_rewrite = _gates.rewrite




def delivery_log(msg: str) -> None:
    """收单哨自己的日志（**不写 `decision_watch.log`、不写 `monitor.log`**）。"""
    line = f"{datetime.now().strftime('%F %T')} [DELIVERY] {msg}"
    print(line, flush=True)
    try:
        p = _delivery_log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _norm_dt(value) -> "datetime | None":
    """台账时间戳归一为 **naive 本地时间**（实现见 `decide_watch_parts.calendar`）。

    台账里有约 5% 的行带 `+08:00`（实测 80 行）；naive 与 aware 直接比较会 `TypeError`，
    而 `pm_watch.parse_iso()` 只认 4 种无时区格式、遇 `+08:00` 返回 `None` ⇒ **静默漏判**
    （比崩更糟）。所以这里统一走 `fromisoformat` 再去掉 tzinfo。
    """
    return _calendar.norm_dt(value)


def _date_of(ts: float) -> str:
    return _calendar.date_of(ts)


def _default_state() -> dict:
    return _state_part.default()


def load_delivery_state() -> dict:
    _state_seams()
    return _state_part.load()


# The latch is **this module's**: ``delivery_tick`` reads it and the self-test
# (via ``_set_sink`` / its own writes) keeps it here, so its storage stays where
# its owner reads it.
_DELIVERY_WRITE_FAILED = False


def _set_write_failed(value: bool) -> None:
    global _DELIVERY_WRITE_FAILED
    _DELIVERY_WRITE_FAILED = bool(value)


def _state_seams() -> None:
    _state_part.bind(state_path=_delivery_state_path, log=delivery_log,
                     set_write_failed=_set_write_failed)


def save_delivery_state(st: dict) -> None:
    _state_seams()
    _state_part.save(st)


def _stats(st: dict, now: float) -> dict:
    today = _date_of(now)
    s = st.get("stats") or {}
    if s.get("date") != today:
        if s.get("date"):
            try:
                p = _delivery_paths()["stats"]
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(s, ensure_ascii=False) + "\n")
            except OSError:
                pass
        s = {"date": today, "hits": 0, "nudges": 0, "summaries": 0, "dedup_skips": 0,
             "merged": 0, "escalations": 0, "undelivered": 0, "false_pos": 0, "missed": 0,
             "no_evidence": 0, "parse_errors": 0,
             # #163：熔断丢弃与 `undelivered`（重试耗尽）是两个事实，分开计。
             "breaker_dropped": 0,
             # #165：本该识别却没识别的 envelope 条数（今日），由本腿从
             # envelope_unknown.log 现算后写入；缺失时页面写 UNKNOWN，不写 0。
             "envelope_mismatch": 0}
        st["stats"] = s
    return s


def stats_inc(st: dict, key: str, n: int = 1, now: float = 0.0) -> None:
    s = _stats(st, now or time.time())
    s[key] = int(s.get(key) or 0) + n


def stats_roll(st: dict, now: float, *, dry: bool = False, flush=None) -> list[str]:
    """日切：旧日 stats 落盘 ＋ 解熔断 ＋ **把缓冲里的追加先发出去**（issue #15 N3／ISS-83）。

    顺序是**必须成功的事在前**：`_stats` 与解熔断都不依赖 flush 结果，flush 再失败
    也不至于「丢一天状态」。flush 逐 key `try`：异常只让本 key 的缓冲留下、下轮再发，
    绝不让 `delivery_tick` 抛出——那会让 `save_delivery_state` 不执行，下一轮重读同一批
    台账行、`seen` 也没落盘 ⇒ 同一批交付重发。

    `last_nudge` **不清**（ISS-83 P0-3）：lwa shim 的 `_nudge_floor()` 拿它的最大值当
    重启下界，清空会让那个下界归零、跨日后护栏失效。窗判定改由 `_window_open()` 做
    日期比对，跨日不再当窗内。
    """
    today = _date_of(now)
    old = (st.get("stats") or {}).get("date")
    if old == today:
        return []
    _stats(st, now)                      # 触发旧日归档 + 新建当日
    tripped = [k for k, v in (st.get("breakers") or {}).items() if not v.get("enabled", True)]
    st["breakers"] = {}
    st["day_nudges"] = {}
    if tripped:
        delivery_log(f"delivery breaker reset (date={today}, was={len(tripped)} issues)")
    _flush_buffers(st, now=now, dry=dry, flush=flush, why="日切")
    return tripped


def _flush_buffers(st: dict, *, now: float, dry: bool, flush=None, why: str) -> int:
    """把 `summaries` 里的缓冲逐 key 发出去；失败**只跳过本 key、保留缓冲**。

    `flush` 可注入（自检要替身），缺省就是 `_flush_one`。返回成功发出的条数。
    """
    send = flush or _flush_one
    sent = 0
    for key, buf in list((st.get("summaries") or {}).items()):
        items = (buf or {}).get("items") or []
        if not items:
            st["summaries"].pop(key, None)
            continue
        try:
            send(st, key, items, dry=dry, now=now)
        except Exception as exc:                        # noqa: BLE001
            delivery_log(f"{why} flush 失败，保留缓冲：{key} {type(exc).__name__}: {exc}")
            continue                                    # 不 pop ⇒ 下轮还会看到它
        st["summaries"].pop(key, None)
        sent += 1
    return sent


def _sessions() -> dict:
    try:
        d = json.loads(_delivery_paths()["sessions"].read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _sid_of(db: dict, key: str) -> str:
    val = db.get(key)
    if isinstance(val, dict):
        val = val.get("id") or val.get("session") or ""
    return val.strip() if isinstance(val, str) else ""


def _project_of_repo(repo: str) -> str:
    """`<owner>/<仓名>` → 小写仓名（与 `pm_watch.repo_to_project()` 同口径）。"""
    if not isinstance(repo, str) or "/" not in repo:
        return ""
    return repo.rsplit("/", 1)[-1].strip().lower()


def _bind_name(repo: str, issue) -> tuple[str, str]:
    try:
        db = json.loads(_delivery_paths()["bind"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown", ""
    rec = (db or {}).get(f"{_project_of_repo(repo)}#{issue}") or {}
    w = rec.get("worker") if isinstance(rec, dict) else None
    if not isinstance(w, dict):
        return "unknown", ""
    return str(w.get("name") or "unknown"), str(w.get("session") or "")


def recipients(env: dict | None, resolve=None) -> list[tuple[str, str]]:
    """收件人入口：有 ``to_role`` 走它，没有就回落到 ``resolve_recipients``（#92 §P0-1b）。

    **``to_role`` 路径仍不实现**（归 #72 之后的单 A）。但它在**投递路径上**
    真实执行：``_send_delivery`` 每条交付都先过这里，所以下面三条判据在生产可达。

    * ``recipients(None) == resolve_recipients("")``；
    * ``recipients({"repo": "o/n", "to_role": []})`` 同（空列表＝广播，不是指定）；
    * ``recipients({"to_role": ["pm"]}, resolve=…)`` 真的走 ``resolve``。

    第二个参数是**收件人解析器**，签名 ``fn(env) -> [(name, sid)]``；缺省 ``None``
    时由本函数自己按 ``env["repo"]`` 走 ``resolve_recipients``（当前项目的 PM）。
    ``to_role`` 有值而无人解析时返回空列表，**不**降级成广播或 supervisor。

    ``scan_deliveries`` 与 ``_selftest_rec`` 仍把 ``pm_key``／``pm_sid`` 写进
    投递载荷；实际收件人以 ``resolve_recipients`` 的项目级 PM 解析为准。
    """
    env = env if isinstance(env, dict) else {}
    if env.get("to_role"):
        return resolve(env) if resolve else []
    return resolve_recipients(str(env.get("repo") or ""))


def resolve_recipients(repo: str) -> list[tuple[str, str]]:
    """Resolve only the current project's PM; never fall back to the supervisor.

    An absent PM leaves the delivery in the undelivered queue. Choosing another
    project's PM is forbidden by ``sessionkeys.preferred_key``'s scope check.
    """
    db = _sessions()
    project = _project_of_repo(repo)
    key = sessionkeys.preferred_key(db, "pm", project)
    sid = _sid_of(db, key) if key else ""
    return [(key, gate_rewrite(sid, key))] if sid else []


def _sink_append(record: dict) -> None:
    """把「本会发出的消息」落到 sink 文件（U1 第二道闸）。

    夹具模式下这是**唯一**的落地方式；生产模式下若也给了 sink，则在真发之前
    先写一行审计（sid/ts/via/正文），便于事后核对「发了什么」。
    """
    path = gate_sink()
    if not path:
        return
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        delivery_log(f"[sink] 写失败（不阻断发送决策）：{exc}")


def delivery_notify(sid: str, text: str, dry: bool) -> bool:
    sid = gate_rewrite(sid)                 # 最后一道保险：任何路径都不许带真 sid 出去
    record = {"ts": time.time(), "sid": sid, "via": "injected send transport", "text": text,
              "dry": bool(dry), "fixture": gate_fixture()}
    if DELIVERY_SINK is not None:            # 自检内注入的内存 sink
        DELIVERY_SINK.append({"sid": sid, "text": text, "dry": dry})
        _sink_append(record)
        return bool(sid)
    if dry:
        _sink_append({**record, "sent": False, "why": "dry"})
        delivery_log(f"[dry-run] 将发给 {sid or '<无收件人>'}：{text}")
        return True
    if not sid:
        delivery_log("无收件人 ⇒ 丢弃")
        return False
    # 夹具模式：只写 sink，绝不 spawn
    if gate_fixture():
        _sink_append({**record, "sent": False, "why": "fixture"})
        delivery_log(f"[fixture] 只写 sink，不发送：{sid[:16]}…")
        return True
    # 生产 + 给了 sink 但没给 ALLOW_SEND ⇒ 只写 sink，不发
    if gate_sink() and not gate_allow_send():
        _sink_append({**record, "sent": False, "why": "sink_without_allow_send"})
        delivery_log(f"[sink] 已记录但未发送（缺 DELIVERY_ALLOW_SEND=1）：{sid[:16]}…")
        return True
    _sink_append({**record, "sent": True})
    try:
        r = _send(sid, text)
    except Exception as exc:  # noqa: BLE001
        delivery_log(f"send 失败：{type(exc).__name__}: {exc}")
        return False
    rc, tail = _send_result(r)
    if rc != 0:
        delivery_log(f"send 失败 rc={rc}：{tail}")
        return False
    delivery_log(f"已发 {sid[:14]}…：{text[:60]}")
    return True


def render_delivery_text(rec: dict) -> str:
    return (f"【收单】{rec['project']}#{rec['issue']} 有交付："
            f"worker={rec['worker_name']}，证据={rec['evidence']}"
            f"（ledger 第 {rec['ledger_line']} 行），"
            f"{datetime.fromtimestamp(rec['detected_ts']).strftime('%H:%M:%S')} 落盘。"
            f"请收：python tools/gh_issue.py show --project {rec['project']} --issue {rec['issue']}")


def _inject(etype: str, payload: dict) -> None:
    """可观测（进 daemon 事件环）；**不承担触发**，失败只记日志。"""
    if DELIVERY_SINK is not None or os.environ.get("DELIVERY_NO_INJECT"):
        return
    try:
        _event_post("/events/inject", {"type": "file", "event": etype, "payload": payload},
                   port=wss_bus().PORT)
    except Exception as exc:  # noqa: BLE001
        delivery_log(f"[可观测] 注入事件失败（daemon down？{type(exc).__name__}）：{etype}")


def _trip_breaker(st: dict, key: str, now: float, dry: bool) -> None:
    st.setdefault("breakers", {})[key] = {"date": _date_of(now), "count": DELIVERY_MAX_PER_DAY + 1,
                                          "enabled": False}
    # The breaker is a noise-reduction device. Announcing its own trip is one
    # more interruption, which is the opposite of what it is for - the log line
    # is the record, and the day rolls over on its own.
    delivery_log(f"breaker tripped: {key} 当日第 {DELIVERY_MAX_PER_DAY + 1} 次交付提醒 ⇒ 该单停发至次日 0 点")



def _window_open(st: dict, key: str, now: float) -> bool:
    """首条发出后 W 秒内 ⇒ 窗内（后续交付合并成一条汇总，不单独打扰）。

    两个条件缺一不可：**同一天**且**未超窗**。只比时间差会在跨日后把昨日的
    `last_nudge` 当今日锚点（23:59:30 发过首条，00:00:10 到的交付被判窗内，
    于是新一天的第一条不进「立即发」）。`last_nudge` 因此不清（见 `stats_roll`），
    日期比对放在这里做。
    """
    last = float((st.get("last_nudge") or {}).get(key) or 0)
    if not last:
        return False
    if _date_of(last) != _date_of(now):
        return False
    return (now - last) < DELIVERY_BURST_WINDOW_S


def _burst_add(st: dict, key: str, rec: dict, now: float) -> None:
    """把一条交付追加进本单当日的缓冲。**只在追加时建壳**。

    不 `setdefault` 预建空壳：空壳会让下一条被误判为「窗内追加」，而首条其实
    已经发完（自检 A-新 守的是这个）。
    `flush_at` 锚在**首条发送时刻**（`last_nudge + W`），不是本条到达时刻：
    锚在到达时刻会让实际最长窗口变成 2×W，红线「不得 >300 秒」就不可验。
    """
    buf = (st.get("summaries") or {}).get(key)
    if buf is None:
        anchor = float((st.get("last_nudge") or {}).get(key) or now)
        buf = {"flush_at": anchor + DELIVERY_BURST_WINDOW_S,
               "items": [], "date": _date_of(now)}
        st.setdefault("summaries", {})[key] = buf
    buf["items"].append({**rec, "line": rec["ledger_line"], "worker": rec["worker_name"]})
    delivery_log(f"并入本单汇总 {key}：{rec['evidence']}（首条已单独提醒）")


def _render_burst(key: str, items: list) -> str:
    """合成一条【收单·汇总】：≤50 条列全部 cid，>50 条列前 50 个 ＋ ledger 行区间。

    单条消息过长会被 send 传输截断，所以超过上限时给定位而不是硬列。
    元素形态两种都收：`_burst_add` 写进去的扁平 dict，和单条 rec 本身。
    """
    evs = [str((it.get("rec") or {}).get("evidence") or it.get("evidence") or "?")
           for it in items]
    shown = evs[:BURST_LIST_MAX]
    more = len(evs) - len(shown)
    body = "、".join(shown)
    if more > 0:
        first = int((items[0].get("rec") or {}).get("ledger_line") or items[0].get("line") or 0)
        last = int((items[-1].get("rec") or {}).get("ledger_line") or items[-1].get("line") or 0)
        body += f"…（共 {len(evs)} 条，见 ledger 第 {first}-{last} 行）"
    return f"【收单·汇总】{key} 另有 {len(evs)} 条交付未单独提醒：{body}。请一并收取。"


def _flush_one(st: dict, key: str, items: list, *, dry: bool, now: float) -> bool:
    """把一批 items 合成一条发出；一条都发不出去就整批落 `undelivered`。

    与 `check_pending`／日切 `stats_roll` **共用这一份失败处置**，不写两份。
    元素形态归一在 `rec = it.get("rec") or it`：`_burst_add` 写扁平形态（`repo`／
    `evidence`／`ledger_line` 都在外层），旧摘要形态把 rec 套在 `"rec"` 键下。
    不用 `assert` 兜形态——`python -O` 会剥掉 assert，`None` 就会当有效值写进
    `undelivered`，那行 `rec=null` 会让 `retry_undelivered` 永久跳过它。
    """
    text = _render_burst(key, items)
    for _n, sid in resolve_recipients(key.split("#")[0]):
        if delivery_notify(sid, text, dry):
            stats_inc(st, "summaries", now=now)
            return True
    for it in items:
        rec = it.get("rec") or it
        if not isinstance(rec, dict) or not rec.get("repo"):
            delivery_log(f"汇总项形态不可用，跳过重试：{key} {type(rec).__name__}")
            continue
        _append_undelivered(st, rec, now)
    delivery_log(f"汇总未投递 ⇒ 落 undelivered：{key} {len(items)} 条")
    return False


def _send_delivery(st: dict, rec: dict, dry: bool, now: float) -> int:
    key = delivery_group(rec)
    text = render_delivery_text(rec)
    # Every delivery resolves the current project's PM through recipients().
    # The adapter takes an env dict; resolve_recipients itself takes a repo.
    # Missing PM means undelivered, never a supervisor fallback.
    targets = recipients(rec, lambda env: resolve_recipients(
        str((env or {}).get("repo") or "")))
    ok = False
    for _name, sid in targets:
        if delivery_notify(sid, text, dry):
            ok = True
            break
    if not ok:
        stats_inc(st, "undelivered", now=now)
        _append_undelivered(st, rec, now)
        delivery_log(f"未投递（无可用收件人）⇒ 落 undelivered 队列，下轮重试：{key} {rec['evidence']}")
        return 0
    st.setdefault("last_nudge", {})[key] = now
    stats_inc(st, "nudges", now=now)
    st.setdefault("pending", {})[rec["dl_id"]] = {
        "repo": rec["repo"], "issue": rec["issue"], "project": rec["project"],
        "evidence": rec["evidence"], "worker_name": rec["worker_name"],
        "nudge_ts": now, "escalated": False,
    }
    _inject(DELIVERY_EVENT, {**{k: rec[k] for k in
                              ("v", "project", "repo", "issue", "worker_name",
                               "worker_session", "pm_key", "pm_sid", "kind",
                               "evidence", "ledger_line")},
                            "detected_at": datetime.fromtimestamp(rec["detected_ts"]).isoformat(timespec="seconds"),
                            "nudged": True, "err": ""})
    return 1


def _append_undelivered(st: dict, rec: dict, now: float) -> None:
    """落一行待重试记录。`enqueued_ts` 取**本轮开始时刻**。

    取 tick 开始时刻才能让 `retry_undelivered` 的「本轮才入队不重试」判据生效：
    取 `now` 也行，但同轮里 `now` 会晚于 `_tick_started`，边界处容易判错，
    所以统一用 tick 起点。
    """
    try:
        p = _delivery_paths()["undelivered"]
        p.parent.mkdir(parents=True, exist_ok=True)
        stamp = float(st.get("_tick_started") or now)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": now, "enqueued_ts": stamp, "rec": rec},
                                ensure_ascii=False) + "\n")
    except OSError:
        pass


def _title_of(note: str) -> str | None:
    """台账 note 里的首行标题（实现见 `decide_watch_parts.titles`）。"""
    return _titles.title_of(note)


def _is_real_delivery(title: str) -> bool:
    """这一行是否声称了一次要占配额的交付（实现见 `decide_watch_parts.titles`）。"""
    return _titles.is_real_delivery(title)


def _ledger_rows() -> list[dict]:
    """全量台账行（供收据判定）；按 (段数, 总大小, 最新 mtime) 缓存。

    #160：台账按月切分，只读 ``ledger.jsonl`` 会漏掉往月的行。
    """
    parts = ledger_split.family(_delivery_paths()["ledger"].parent)
    if not parts:
        return []
    try:
        key = (len(parts), sum(p.stat().st_size for p in parts),
               max(p.stat().st_mtime_ns for p in parts))
    except OSError as exc:
        raise DeliveryLedgerError(f"台账段不可读：{exc}") from exc
    cache = _LEDGER_CACHE
    if cache.get("key") == key:
        return cache.get("rows") or []
    errors: list[str] = []
    rows, _bad = ledger_split.read_rows(None, segments=parts, errors=errors)
    if errors and not rows:
        raise DeliveryLedgerError("台账读不出：" + "；".join(errors))
    cache.update({"key": key, "rows": rows})
    return rows


class DeliveryLedgerError(RuntimeError):
    """A ledger segment could not be read, so "no receipt" would be a guess."""


_LEDGER_CACHE: dict = {}


def has_pm_receipt(repo: str, issue, after_ts: float, within_s: float = DELIVERY_ESCALATE_S) -> bool:
    """收据判据（可机判）：该单有 `role=pm` 且 `act ∈ {comment,label,close}` 的行落在
    `(after_ts, after_ts+within_s]`。

    **排除 `bind`**：实测 bind 占「首次动作」约 30%，把它算作收据会让升级永远响不了
    （收单哨退化成「只会更吵、不会更响」）。
    """
    for rec in _ledger_rows():
        if str(rec.get("role") or "").lower() != "pm":
            continue
        if rec.get("repo") != repo or rec.get("issue") != issue:
            continue
        if str(rec.get("act") or "").lower() not in {"comment", "label", "close"}:
            continue
        t = _norm_dt(rec.get("t"))
        if t is None:
            continue
        delta = t.timestamp() - after_ts
        if 0 < delta <= within_s:
            return True
    return False


def _prune(st: dict, now: float) -> None:
    cutoff = now - DELIVERY_SEEN_DAYS * 86400
    seen = st.get("seen") or {}
    st["seen"] = {k: v for k, v in seen.items() if float(v or 0) >= cutoff}


def delivery_group(rec: dict) -> str:
    """日额／熔断／汇总的**分组**键：``repo#issue``。

    分组是**按单**的：同单当日第 2 条起并入当日汇总（``_burst_add``，上限
    ``DELIVERY_MAX_PER_DAY`` 条），熔断也以「一张单」为单位计数（自检 N 就是照
    这个口径写的：熔断键 ``owner/x#999`` 只停该单）。
    把 ``evidence`` 并进这个键会让「同单第二条交付」绕过日额，
    等于废掉限流。

    这里只把内联表达式提成命名函数，行为与改前一字不差（ISS-92 P1-1 复核后：
    方案 §P0-1a 的「撞键」前提不成立，去重键从未用 ``split`` 丢过 evidence）。
    """
    return f"{rec['repo']}#{rec['issue']}"


def enqueue_delivery(st: dict, rec: dict, *, dry: bool, now: float,
                     no_cooldown: bool = False, no_merge: bool = False,
                     breaker_off: bool = False) -> int:
    """一条交付进投递决策。返回本轮**实际发送**条数（0 或 1）。

    三层结构（ISS-83）：① 证据去重 → ② 同单当日第 1 条立即发、其后 W 秒内的
    追加并入汇总 → ③ 当日超过 ``DELIVERY_MAX_PER_DAY`` 条 ⇒ 只停该单。

    ``no_cooldown``／``no_merge`` 是**兼容形参**：ISS-83 删掉了「冷却窗」与
    「第 2 次起延后 30 分钟」两条条件（窗判定改由 ``_window_open`` 承担，合并不再
    可关），但 lwa shim 的两处包装与三个 safkc 测试仍按位置传它们。留着不分支，
    免得调用方 ``TypeError``；两个开关都不再有行为。

    ``breaker_off`` 是**唯一**的强制发出口（历史名，语义＝强制立即发送）：三处
    抑制（熔断、当日超限、窗内合并）全部跳过。入参名不改——lwa shim 的两处包装
    按名传它（用户令：lwa 封存），改名会 ``TypeError``。语义在该名字里说不全，
    故入口处折成本地 ``force_send``，下面三处抑制与内部转发一律用这个局部名。
    禁止新增第二个布尔旁路（如 ``skip_window``／``force``）：两条并存必然有一条
    被漏改，ISS-83 P0-1 就是第三处抑制没跟着改。
    """
    # `breaker_off` 只在本行作为入参被读；其后一律用局部名表达同一件事。
    force_send = breaker_off
    key = delivery_group(rec)
    # The dedup key keeps the **whole** evidence, prefix included: ``cid:57``
    # and ``ledger:57`` are two deliveries of one issue, and a key that dropped
    # the prefix would read the second as a replay of the first. This is the
    # expression that was already here before #92 - kept verbatim, now with the
    # reason written down (P1-1: the "collision" §P0-1a was written for never
    # existed in this line).
    skey = f"{key}#{rec['evidence']}"
    stats_inc(st, "hits", now=now)
    if skey in (st.get("seen") or {}):
        stats_inc(st, "dedup_skips", now=now)
        return 0
    st.setdefault("seen", {})[skey] = now
    _prune(st, now)

    # A delivery the PM has already answered is not a nudge the breaker should
    # count. The counter means "I told the supervisor and nothing came back";
    # several delivery rounds on one issue is a normal rhythm - a worker fixes,
    # delivers again, and the PM answers each time - and counting those tails
    # as unanswered nudges trips the breaker on a healthy thread (#80).
    if has_pm_receipt(rec["repo"], rec["issue"], after_ts=rec["detected_ts"]):
        stats_inc(st, "pm_receipted", now=now)
        return 0

    today = _date_of(now)
    day = (st.setdefault("day_nudges", {}).get(key) or {})
    if day.get("date") != today:
        day = {"date": today, "count": 0}
        st["day_nudges"][key] = day

    br = (st.get("breakers") or {}).get(key) or {}
    tripped = br.get("date") == today and br.get("enabled") is False
    if tripped and not force_send:
        _breaker_ledger.track(
            _delivery_paths()["undelivered"], rec, now,
            bump=lambda: stats_inc(st, "breaker_dropped", now=now),
            log=delivery_log)
        stats_inc(st, "dedup_skips", now=now)
        delivery_log(f"熔断中，跳过 {key} {rec['evidence']}")
        return 0

    day["count"] = int(day.get("count") or 0) + 1
    if day["count"] > DELIVERY_MAX_PER_DAY and not force_send:
        _trip_breaker(st, key, now, dry)
        _breaker_ledger.track(
            _delivery_paths()["undelivered"], rec, now,
            bump=lambda: stats_inc(st, "breaker_dropped", now=now),
            log=delivery_log)
        stats_inc(st, "dedup_skips", now=now)
        return 0

    if not force_send and _window_open(st, key, now):
        _burst_add(st, key, rec, now)
        stats_inc(st, "merged", now=now)     # 合并 ≠ 去重：`dedup_skips` 只记真丢的
        return 0

    return _send_delivery(st, rec, dry, now)


# 未包装的实现本体（ISS-83 退修）。lwa 的 shim 会把 `enqueue_delivery` 在**内存里**
# 换成加护栏的包装（`setattr` 到本模块全局）。自检要验不改写过的语义时走这个引用：
# 它在导入时绑定，不随全局改名而变。生产路径不受影响——包装只是加护栏，最终仍调用本体。
_ENQUEUE_IMPL = enqueue_delivery


def scan_deliveries(st: dict, *, dry: bool, now: float, force_replay: bool = False,
                    no_cooldown: bool = False, no_merge: bool = False,
                    breaker_off: bool = False) -> int:
    """增量读台账，产出/发送「交付」提醒。返回本轮**实际发送**条数。

    ``breaker_off`` 是唯一的强制开关（历史名，语义＝强制立即发送），原样转给
    ``enqueue_delivery``——那里才折成局部 ``force_send``。本函数只做透传，不另起
    第二个名字：lwa shim 的包装按名转发 ``breaker_off``，改名即 ``TypeError``。
    """
    p = _delivery_paths()["ledger"]
    if not p.is_file():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch(exist_ok=True)
            delivery_log("ledger_created: 台账不存在，已创建空文件并建立空文件基线")
        except OSError as exc:
            delivery_log(f"ledger_create_failed: {type(exc).__name__}: {exc}")
            return 0
    try:
        size = p.stat().st_size
    except OSError:
        return 0

    # ---- U2（issue #15 第一笔退修）：把「是否需要重建基线」与「offset 是否为 0」**解耦**
    #
    # 旧实现把 `offset <= 0` 当「状态坏了」⇒ 空台账（或 logrotate 截断到 0）建完基线后
    # offset 恒为 0 ⇒ **每一轮都重建、期间新行全吞**，且重启也不修（状态文件里
    # baseline_established 一直是 true，但判据每次都先命中 offset_zero）。这是「永久失聪」。
    #
    # 新判据：
    #   · 缺 `baseline_established`／JSON 坏／文件不存在     ⇒ 重建（真·损坏）
    #   · `offset` 键**缺失**或不是非负整数                  ⇒ 重建（真·损坏）
    #   · `size < offset`（文件缩水／被截断）                ⇒ 重建**一次**，之后 offset=size 正常增量
    #   · `offset == 0` 且 `size == 0`（空台账）             ⇒ **正常状态**，不重建
    #   · `offset == 0` 且 `size > 0`（首部署后追加了行）     ⇒ 正常从 0 读
    #
    # 「首次部署空文件」与「状态损坏」的区分靠的是 **offset 键在不在**，不是它的值。
    reason = ""
    off_raw = st.get("offset")
    # V1 补修（方案 A）：`offset` 默认为 **None**，所以 `is None` 能真正区分
    # 「从未写过 offset」与「显式写入的 0（空台账，合法）」。旧写法 `"offset" not in st`
    # 是死代码——`_default_state()` 预填了 0，该键恒存在。
    off_ok = (isinstance(off_raw, int) and not isinstance(off_raw, bool) and off_raw >= 0)
    if not st.get("baseline_established"):
        reason = st.get("_baseline_reason") or "no_flag"
    elif off_raw is None or not off_ok:
        reason = "offset_invalid"
    elif size < int(off_raw):
        reason = "shrunk"

    if reason:
        st["offset"] = size
        st["baseline_established"] = True
        # 只清半行：`seen`／`pending` **不清**——重建基线的意思是不回放历史，
        # 不是忘记已经提醒过谁。清了会让同一条证据重建后重新提醒一遍。
        st["pending_partial"] = ""
        delivery_log(f"baseline rebuilt (reason={reason}) offset={size}")
        return 0

    off = 0 if force_replay else int(off_raw)
    if size == off and not force_replay:
        return 0
    if size < off:
        return 0
    try:
        with p.open("rb") as fh:
            fh.seek(off)
            chunk = fh.read(size - off)
    except OSError:
        return 0
    text = ("" if force_replay else (st.get("pending_partial") or "")) + chunk.decode("utf-8", "replace")
    pieces = text.split("\n")
    partial = pieces.pop()
    st["pending_partial"] = partial
    if partial and partial != (st.get("last_partial") or ""):
        st["last_partial"] = partial
        stats_inc(st, "parse_errors", now=now)     # 尾部半行（未成行）——计数但**不消费**
    if force_replay:
        st["line_no"] = 0
    st["offset"] = size

    sent = 0
    for i, raw in enumerate(pieces):
        st["line_no"] = int(st.get("line_no") or 0) + 1
        line_no = st["line_no"]
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            stats_inc(st, "parse_errors", now=now)
            continue
        if not isinstance(row, dict):
            continue
        if str(row.get("role") or "").lower() != "worker":
            continue
        if str(row.get("act") or "").lower() != "comment":
            continue
        if row.get("ok") is not True:
            continue
        repo = str(row.get("repo") or "")
        issue = row.get("issue")
        if not repo or issue is None:
            continue
        note = str(row.get("note") or "")
        # E-2b（ISS-83）：证据**只认** `cid:`。旧写法的 `ledger:<行号>` 兜底造出的
        # 是一条没有可核对证据的提醒——收件人拿到行号也确认不了「哪一次交付」。
        # 没有 cid 的台账行因此**不建 rec、不发**，只计数 `stats.no_evidence`。
        # 代价写明：这类交付**没有自动告警，靠人读台账**。
        if not note.startswith("cid:"):
            stats_inc(st, "no_evidence", now=now)
            continue
        # ISS-99：**探针只看标题**。台账行带 `title:<首行>` 时，首行必须是五段式
        # 且动作在白名单、且不是 `[调试]`，才算一次真交付。
        #
        # 旧行没有 title 段：按保守方向处理——**不计数**。理由是不计数只让提醒
        # 少一条（人可读台账），而把探针算成交付会让熔断提前触发、真交付被静默。
        title = _title_of(note)
        if title is None:
            stats_inc(st, "no_title", now=now)
            continue
        if not _is_real_delivery(title):
            stats_inc(st, "probe_skipped", now=now)
            continue
        evidence = note
        worker_name, worker_sid = _bind_name(repo, issue)
        proj = _project_of_repo(repo)
        # `pm_sid` 是**死字段**（#72 已按 QA P1-① 处置）：它只随 `rec` 进
        # `DELIVERY_EVENT`，而该事件在 safkc 内除定义外**消费方为 0**，所以
        # 解析它不产生任何行为。值与 `pm_key` 同源（`f"pm-{proj}"` 裸键），
        # ①级删掉后**不再查**——留空串保持载荷形状，消费方将来接上也不会
        # 拿到一个「看起来像真收件人」的 sid。真要写它，须等单 A 的
        # `resolve_delivery_targets` 给出权威来源。
        pm_sid = ""
        rec = {
            "v": 1, "project": proj, "repo": repo, "issue": issue,
            "worker_name": worker_name, "worker_session": worker_sid,
            "pm_key": f"pm-{proj}" if proj else "", "pm_sid": pm_sid,
            "kind": "comment", "evidence": evidence, "ledger_line": line_no,
            "detected_ts": now, "dl_id": f"dl-{line_no}",
        }
        # 转发用**入参名**：调用链上可能套着外部包装（`_guard_enqueue_delivery` 的
        # 签名不在本仓，本单禁改），它按名转发 `breaker_off`。这里传原值即可——
        # 本模块入口那一行把它折成 `force_send`，语义仍是「三处抑制全跳过」。
        sent += enqueue_delivery(st, rec, dry=dry, now=now, no_cooldown=no_cooldown,
                                 no_merge=no_merge, breaker_off=breaker_off)
    return sent


def check_pending(st: dict, *, dry: bool, now: float) -> dict:
    """① 把到期的本单汇总 flush 出去 ② 1h 无收据 ⇒ 升级。"""
    out = {"summaries": 0, "escalations": 0}
    for key, buf in list((st.get("summaries") or {}).items()):
        items = (buf or {}).get("items") or []
        if not items:
            st["summaries"].pop(key, None)      # 空壳一律清掉，免得被当窗内追加
            continue
        if float((buf or {}).get("flush_at") or 0) > now:
            continue
        # 逐 key `try`：与日切同一份失败处置。异常必须停在本 key 里——抛到
        # `delivery_tick` 外面会让 `save_delivery_state` 不执行，下一轮重读同一批
        # 台账行、`seen` 也没落盘 ⇒ 同一批交付重发，且缓冲永远发不出去。
        try:
            if _flush_one(st, key, items, dry=dry, now=now):
                out["summaries"] += 1
        except Exception as exc:                        # noqa: BLE001
            delivery_log(f"汇总 flush 失败，保留缓冲：{key} {type(exc).__name__}: {exc}")
            continue                                    # 不 pop ⇒ 下轮再试
        st["summaries"].pop(key, None)

    for dl_id, rec in list((st.get("pending") or {}).items()):
        if rec.get("escalated"):
            continue
        nudge_ts = float(rec.get("nudge_ts") or 0)
        if now - nudge_ts < DELIVERY_ESCALATE_S:
            continue
        if has_pm_receipt(rec["repo"], rec["issue"], nudge_ts):
            rec["escalated"] = True          # 已收，标记后不再检查
            continue
        text = (f"【收单·升级】{rec['project']}#{rec['issue']} 的交付提醒（{rec['evidence']}，"
                f"{datetime.fromtimestamp(nudge_ts).strftime('%H:%M:%S')} 发出）"
                f"60 分钟内该单无任何 pm comment/label/close 台账行，疑似空转，请处置。")
        for _name, sid in resolve_recipients(rec["repo"]):
            if delivery_notify(sid, text, dry):
                out["escalations"] += 1
                stats_inc(st, "escalations", now=now)
                break
        rec["escalated"] = True
        delivery_log(f"升级：{rec['project']}#{rec['issue']} {rec['evidence']}（1h 无收据）")
    _prune_pending(st, now)
    return out


def _prune_pending(st: dict, now: float | None = None) -> None:
    """`pending` 只留**已升级**的、且 `nudge_ts` 在 ``DELIVERY_SEEN_DAYS`` 天内的条目。

    三个判据按序执行：

    1. **未升级的一条都不丢**：它们是升级判定的输入，丢了就等于放弃告警。
    2. **升级且超 7 天的丢掉**（P1-1，ISS-83 退修）：升级已经发过、账也记过，
       留着只让状态文件无界增长；实测 12 条 30 天前的已升级条目 12/12 全留。
       判据与 ``_prune`` 的 `seen` 窗同一常量 ``DELIVERY_SEEN_DAYS``，不另设天数。
    3. **`MAX` 只在升级集合内按 `nudge_ts` 最旧淘汰**：淘汰的必是升过级的最早那批。
    """
    pending = st.get("pending") or {}
    ts_now = time.time() if now is None else float(now)
    cutoff = ts_now - DELIVERY_SEEN_DAYS * 86400
    escalated = []
    for k, v in list(pending.items()):
        if not (v or {}).get("escalated"):
            continue
        if float((v or {}).get("nudge_ts") or 0) < cutoff:
            pending.pop(k, None)
            continue
        escalated.append((k, v))
    if len(escalated) <= DELIVERY_PENDING_MAX:
        return
    escalated.sort(key=lambda kv: float((kv[1] or {}).get("nudge_ts") or 0))
    for k, _v in escalated[:len(escalated) - DELIVERY_PENDING_MAX]:
        pending.pop(k, None)


def retry_undelivered(st: dict, *, dry: bool, now: float) -> int:
    """`delivery_undelivered.log` 的**读取方**（不是死信）：每轮重试未投递的记录。

    **P1-1（退修）**：同一 tick 内刚落队列的条目不参与本轮重试——否则
    `scan_deliveries` 落队列后本函数立刻又读又发，同一轮发两次
    （实测 `stats.undelivered=2`、日志 2 条、队列 2 行）。

    **U-新（ISS-83）**：offset 只按**整行**推进，遇到本轮才入队的行就 `break`。
    旧写法无条件把 offset 推到文件末尾、还用 `continue` 跳过整行，两件事同时发生
    ⇒ 本轮入队的那行被越过、下轮永远读不到（实测 `off=277/277`、次轮 `retried=0`）。
    `break` 之后 offset 停在「第一个本轮才入队的行之前」，下轮从那里继续。
    """
    p = _delivery_paths()["undelivered"]
    try:
        size = p.stat().st_size
    except OSError:
        return 0
    reason = str(st.get("_baseline_reason") or "")
    off_raw = st.get("undelivered_offset")
    off_ok = isinstance(off_raw, int) and not isinstance(off_raw, bool) and off_raw >= 0
    if reason or not off_ok or off_raw > size:
        st["undelivered_offset"] = size
        delivery_log(f"拒绝未达重试：状态基线不可信（{reason or 'offset_invalid'}）"
                     f"⇒ 游标推到 EOF={size}，历史发送 0 条")
        return 0
    off = off_raw
    if size == off:
        return 0
    try:
        with p.open("rb") as fh:
            fh.seek(off)
            chunk = fh.read(size - off)
    except OSError:
        return 0
    pieces = chunk.decode("utf-8", "replace").split("\n")
    partial = pieces.pop()                     # 尾半行：不消费，也不计字节
    tick_started = float(st.get("_tick_started") or now)
    sent = 0
    consumed = 0                               # 只累加**整行**字节，含行尾换行
    for raw in pieces:
        if float(_undelivered_ts(raw) or 0) >= tick_started:
            break                              # 本轮才入队 ⇒ 留到下一轮，从这里续读
        consumed += len(raw.encode("utf-8")) + 1
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if _breaker_ledger.is_breaker_row(item):
            continue                           # #163 留痕行：只记录，不补发
        rec = item.get("rec") or item         # 两种形态：套 rec，或扁平即 rec
        if not isinstance(rec, dict) or not rec.get("repo"):
            continue
        if _send_delivery(st, {**rec, "detected_ts": rec.get("detected_ts") or now}, dry, now):
            sent += 1
    st["undelivered_offset"] = off + consumed
    return sent


def _undelivered_ts(raw: str) -> float:
    """读一条 undelivered 行的入队时刻；读不出返回 0.0（当旧行，照常重试）。

    显式写了 `enqueued_ts` 就**只认它**，包括 0（#163 的熔断留痕行）。写成
    `item.get("enqueued_ts") or item.get("t")` 会让 0 落回 `t`（本轮时刻），
    那行就被判成「本轮才入队」而 `break` 在它上面、冻住 offset——它自己下轮
    再被读、再被认成新行，后面的真未投递行永远等不到重试。
    """
    try:
        item = json.loads(raw)
    except ValueError:
        return 0.0
    if not isinstance(item, dict):
        return 0.0
    if "enqueued_ts" in item:
        try:
            return float(item["enqueued_ts"])
        except (TypeError, ValueError):
            return 0.0
    try:
        return float(item.get("t") or 0)
    except (TypeError, ValueError):
        return 0.0


def _write_hb(name: str, extra: dict | None = None) -> None:
    """写**本模块专属**的守护心跳（G-2/G-3：一路一个文件，唯一写者）。

    只在本进程未隔离时写——隔离实例不该污染生产心跳目录；
    隔离态下写到自己 state root 里也无妨（the injected heartbeat bridge 指向同一 root）。
    """
    try:
        _write_heartbeat(name, extra)
    except Exception as exc:  # noqa: BLE001  心跳失败不拖垮收单主流程
        print(f"decide_watch: heartbeat failed: {type(exc).__name__}: {exc}", flush=True)


def delivery_tick(*, dry: bool, now: float | None = None) -> dict:
    """主循环每轮调用：日切 → 扫描 → 汇总/升级 → 未投递重试 → 心跳。"""
    if _DELIVERY_WRITE_FAILED:
        return {"sent": 0, "summaries": 0, "escalations": 0, "retried": 0,
                "offset": 0, "pending": 0, "blocked": "state_write_failed"}
    now = time.time() if now is None else now
    st = load_delivery_state()
    st["_tick_started"] = now                 # P1-1：本轮入队的不参与本轮 retry
    stats_roll(st, now, dry=dry)
    sent = scan_deliveries(st, dry=dry, now=now)
    pend = {"summaries": 0, "escalations": 0}
    if now - float(st.get("last_pending_check") or 0) >= DELIVERY_PENDING_CHECK_S:
        st["last_pending_check"] = now
        pend = check_pending(st, dry=dry, now=now)
    retried = retry_undelivered(st, dry=dry, now=now)
    envelope_unknown.tick(st, now, paths=_delivery_paths, stats=_stats,
                          date_of=_date_of, log=delivery_log)
    if now - float(st.get("last_heartbeat") or 0) >= DELIVERY_HEARTBEAT_S:
        st["last_heartbeat"] = now
        delivery_log(f"scan ok offset={st.get('offset')} pending={len(st.get('pending') or {})}")
    # G-2：收单哨自己的心跳（与 decide_watch 进程心跳分开，各自阈值、独立告警）
    _write_hb("delivery_watch", {"offset": st.get("offset"),
                                 "pending": len(st.get("pending") or {}),
                                 "sent": sent})
    if not dry:
        save_delivery_state(st)
    return {"sent": sent, **pend, "retried": retried,
            "offset": st.get("offset"), "pending": len(st.get("pending") or {})}


def send_mode(dry_run_hint: bool = False) -> tuple[str, str, int]:
    """三态自证（issue #18 本体）：返回 `(mode, 说明, 退出码)`。

    **只读**：不 mkdir、不写 state、不走 `log()`（R3 约束）。
    **必须能被活体持锁现场调用**：因此它排在 `main()` 最前，先于 `acquire_lock()`。

    三态判据（与生产语义一一对应）：
      fixture —— `DELIVERY_FIXTURE=1`（假 sid ＋ sink，绝不外发）
      dry     —— 给了 sink 但没给 `DELIVERY_ALLOW_SEND=1`，**或**命令行 `--dry-run`
      real    —— 其它（生产默认真发）
      unknown —— 读环境异常 / 三态无法判定（**不静默当 real**）
    """
    try:
        fx = gate_fixture()
        sink = gate_sink()
        allow = gate_allow_send()
    except Exception as exc:  # noqa: BLE001
        return "unknown", f"读环境失败：{type(exc).__name__}: {exc}", EXIT_SEND_MODE_UNKNOWN
    if fx:
        return "fixture", f"(fixture=1, sink={'已设' if sink else '未设'}) ⇒ 假 sid＋只写 sink", 0
    if dry_run_hint:
        return "dry", "(--dry-run) ⇒ 只打印不发送", 0
    if sink and not allow:
        return "dry", "(sink 已设但未设 ALLOW_SEND=1) ⇒ 只写 sink 不发送", 0
    if sink and allow:
        return "real", "(sink＋ALLOW_SEND=1) ⇒ 真发并留审计", 0
    return "real", "(未设 fixture/sink) ⇒ 生产真发", 0


def print_send_mode(dry_run_hint: bool = False) -> int:
    mode, why, rc = send_mode(dry_run_hint)
    print(f"send_mode={mode}")
    print(why)
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", dest="self_test", action="store_true",
                    help="跑收单哨 A–O 十五项自检（隔离 TemporaryDirectory，全程 dry，绝不外发）")
    ap.add_argument("--send-mode", dest="send_mode", action="store_true",
                    help="只读打印发送模式（real|fixture|dry|unknown），不加锁、不写盘")
    ap.add_argument("--port", type=int, default=0, help="daemon 端口（默认取 WSS_BUS_PORT/58800）")
    ap.add_argument("--wait", type=float, default=20.0, help="长轮询等待秒数")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印不发送")
    ap.add_argument("--no-cursor", action="store_true",
                    help="忽略游标（反例用：证明首轮不设 since 会刷屏）")
    ap.add_argument("--supervisor", default="", help="覆盖 supervisor sid（测试用）")
    ap.add_argument("--self-check", dest="self_check", action="store_true",
                    help="只检查调用方注入是否完整，不跑轮询")
    ap.add_argument("--max-age", type=float, default=MAX_AGE_S)
    ap.add_argument("--force", action="store_true",
                    help="越过单实例锁（救场用；会打印醒目警告）")
    ap.add_argument("--install-autostart", dest="install_autostart", action="store_true",
                    help="注册登录自启（默认 startup 后端＝零提权；--backend scheduled 需 UAC）")
    ap.add_argument("--uninstall-autostart", dest="uninstall_autostart", action="store_true",
                    help="卸载登录自启（回读确认）")
    ap.add_argument("--backend", default="", choices=[""] + list(autostart.BACKENDS),
                    help="自启后端（缺省按平台；空串＝未显式指定）")
    args = ap.parse_args(argv)
    if args.self_check:
        return self_check()
    if args.send_mode:
        # issue #18 本体：只读查询，**不加锁**，且必须在任何 state 操作之前
        return print_send_mode(dry_run_hint=bool(args.dry_run))
    if args.self_test:
        return self_test()
    missing = missing_injections()
    if missing:
        print(f"[decide_watch] 拒绝运行：未注入 {', '.join(missing)}", file=sys.stderr)
        return 9
    # 夹具闸：**任何入口**（含 --once）都要先过，绝不静默退化成真发
    gate_err = gate_check()
    if gate_err:
        print(f"[decide_watch] 拒绝运行：{gate_err}", file=sys.stderr)
        delivery_log(f"拒绝运行：{gate_err}")
        return EXIT_FIXTURE_INVALID
    if args.install_autostart:
        return install_autostart(dry_run=args.dry_run, backend=args.backend)
    if args.uninstall_autostart:
        return uninstall_autostart(backend=args.backend, dry_run=args.dry_run)
    # ISS-55 ③：心跳名未注册 ⇒ 这条腿在 `/healthz` 里彻底不可见（连 missing 都不报）。
    # 必须启动即报错，不带病起跑。注册动作由主管在 state/guardian_extra.json 亲手做。
    reg_problem = notice_registration_problem()
    if reg_problem:
        print(f"[decide_watch] 拒绝运行：{reg_problem}", file=sys.stderr)
        delivery_log(f"拒绝运行：{reg_problem}")
        return EXIT_NOTICE_UNREGISTERED
    port = args.port or wss_bus().PORT

    cur = {} if args.no_cursor else load_cursor()
    since = int(cur.get("seq") or 0)
    first = since <= 0
    boot_now = ""
    h = health(port)
    if not h:
        log(f"daemon 不可用（port={port}）⇒ 拍板哨主路径不可用，"
            f"请用调用方注入的 fallback poller")
    else:
        boot_now = str(h.get("boot_id") or "")
        if first:
            # 首轮不发送：把游标推到「当前末尾」，不为存量事件补发通知
            since = int(h.get("seq") or 0)
            log(f"首轮：游标起点 seq={since}（存量事件不补发）")
            save_cursor(since, boot_now)
        elif cur.get("boot_id") and boot_now and cur["boot_id"] != boot_now:
            log(f"daemon 重启（boot {cur['boot_id']} → {boot_now}）⇒ 全量重扫一次并告警")
            since = 0
    ok, why = acquire_lock(force=args.force)
    if not ok:
        return EXIT_LOCKED
    log(f"decide_watch 起：port={port} since={since} wait={args.wait}s"
        f"{' [dry-run]' if args.dry_run else ''}")

    backoff = BACKOFF_MIN
    try:
        return _loop(args, port, since, boot_now, backoff)
    finally:
        release_lock()


def _loop(args, port: int, since: int, boot_now: str, backoff: float) -> int:
    """主消费循环（抽出以便 main 用 try/finally 统一释放锁）。"""
    liveness_next = 0.0          # ISS-69：首轮立刻巡检一次
    while True:
        # issue #16 退修 P1-3：健康核必须在**循环入口**跑——上一版挂在 fetch_events
        # 之后，daemon 不可达时直接 continue，永远走不到核（QA 用 --port 59999 实测零行）。
        # 「daemon 挂了」恰恰是最需要知道 supervisor 键死没死的时候。
        check_supervisor_health(port)
        # G-2：decide_watch **进程本身**的心跳（与收单哨分开，各自阈值、独立告警）
        _write_hb("decide_watch", {"loop": True})
        try:                       # issue #15 第一笔：收单哨（异常不拖垮拍板哨主循环）
            delivery_tick(dry=bool(getattr(args, "dry_run", False)))
        except Exception as exc:   # noqa: BLE001
            delivery_log(f"delivery_tick 异常（不阻断主循环）：{type(exc).__name__}: {exc}")
        data = fetch_events(since, args.wait, port)
        if data is None:
            # 退避序列 1,2,4,8,16,30：**先睡当前值再翻倍**（先翻倍会让第一轮睡 2s，
            # 与验收要求的起点 1 不符）。
            if args.once:
                return 1
            log(f"daemon 不可达，{backoff:.1f}s 后重试；"
                f"若长期不可用请用 the injected fallback poller fallback")
            time.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)
            continue
        backoff = BACKOFF_MIN
        # ISS-55 P1-A：游标超前 daemon ⇒ **必须真的退回去重扫**，只记 delta 会把
        # 回退窗口里的事件永久丢掉。
        #
        # 退回的**不是** `daemon_seq`：`/events?since` 是排他的（只给 `seq > since`），
        # 而窗口里那些事件（`daemon_seq+1 .. old_cursor`）的 seq 恰恰 ≤ 现 daemon 的
        # `seq`，以 `daemon_seq` 为下界一条都取不到——那等于换个姿势再丢一次。
        # 所以退回 0 做**全量重扫**（与上面「早于环形缓冲起点 ⇒ since = 0」同一套处置）：
        # 环只留最近 N 条，重扫成本有限；已投过的靠**指纹判重**一条都不会重发，
        # 没投过的正好补上。这就是 P1-A 要的「既不重发、也不丢」。
        delta = notice_cursor_rollback(since, int(data.get("seq") or 0))
        if delta is not None:
            since = 0          # 不落盘：进程若在此重启，main() 会再判一次回退，不丢事件
            continue
        oldest = int(data.get("oldest_seq") or 0)
        dropped = data.get("dropped") or []
        if since and oldest and since + 1 < oldest:
            log(f"游标 seq={since} 早于环形缓冲起点 {oldest} ⇒ 有事件被淘汰，全量重扫一次")
            since = 0
            continue
        if dropped:
            log(f"daemon 报了丢失区间（{dropped[-1]}）⇒ 已越过，继续")
        evs = data.get("events") or []
        rsid = supervisor_sid(args.supervisor)
        handle(evs, rsid, args.dry_run, args.max_age)
        # ISS-55：主管投递哨独立一腿。**落在上面那个 try 之外**（方案 A8）——
        # 它抛异常就该冲出 `_loop` → `finally: release_lock()` → 进程退出 → 心跳消失，
        # 这样「腿死了」可被发现；再包一层 try 就重演「腿死而进程心跳照旧 ok」。
        # 回退已在上面处理（退回 daemon_seq 重扫）；已投过的靠指纹判重，绝不会因回退重发。
        attempted: set = set()          # 一轮 = 一次「消费＋重试」，升级按轮数算
        handle_supervisor_notices(evs, dry=args.dry_run, port=port,
                                  attempted=attempted)
        _retry_pending(dry=args.dry_run, port=port, attempted=attempted)
        # ISS-69：活性巡检独立一腿，按自己的间隔跑（本轮 `/events` 长轮询可能只走了
        # 几秒，不能拿「轮」当时间）。与前面两条腿一样**不包 try**：腿异常必须冲出
        # `_loop` 让心跳消失，否则就是「腿死而进程心跳照旧 ok」。
        if liveness_next <= time.time():
            # P0-① 第 2 条：`--supervisor` 必须真的传下去。上一版这里没传，
            # 于是 `--supervisor <sid>` 对活性网完全无效——连救场都救不了。
            worker_liveness_tick(dry=args.dry_run, port=port,
                                 supervisor=str(getattr(args, "supervisor", "") or ""))
            liveness_next = time.time() + _liveness_settings()["interval_s"]
        nxt = int(data.get("next_seq") or (since + 1))
        if evs:
            since = max(int(e.get("seq") or since) for e in evs)
        else:
            since = max(since, nxt - 1)
        boot_now = str(data.get("boot_id") or boot_now)
        save_cursor(since, boot_now)
        if args.once:
            return 0




# --------------------------------------------------------------------- 自启（issue #17 项 7）
# 250 lines of scheduler work moved to :mod:`decide_watch_parts.autostart_install`
# (ISS-132 C2). It shares no state with the three consumer legs, and the workbench
# resolves these names **on this module**, so the forwarders stay here.
from .decide_watch_parts import autostart_install as _autostart_install

EXIT_REGISTER_FAILED = _autostart_install.EXIT_REGISTER_FAILED
EXIT_VERIFY_FAILED = _autostart_install.EXIT_VERIFY_FAILED
EXIT_UNINSTALL_FAILED = _autostart_install.EXIT_UNINSTALL_FAILED
EXIT_OK = _autostart_install.EXIT_OK
EXIT_STARTUP_INSTALL_FAILED = _autostart_install.EXIT_STARTUP_INSTALL_FAILED
EXIT_STARTUP_UNINSTALL_FAILED = _autostart_install.EXIT_STARTUP_UNINSTALL_FAILED

AUTOSTART_NAME = lambda: _cfg().autostart_name


def _autostart_seams() -> None:
    """Hand the parts module this module's four seams, on every entry point."""
    _autostart_install.bind(config=_cfg, windowless=_windowless,
                            ps_json=_ps_bridge, module_path=Path(__file__))


def _this_spec():
    _autostart_seams()
    return _autostart_install._this_spec()


def _norm_backend(backend: str) -> str:
    _autostart_seams()
    return _autostart_install._norm_backend(backend)


def startup_install(dry_run: bool = False) -> int:
    _autostart_seams()
    return _autostart_install.startup_install(dry_run=dry_run)


def startup_uninstall(dry_run: bool = False) -> int:
    _autostart_seams()
    return _autostart_install.startup_uninstall(dry_run=dry_run)


def _ps_json(script: str, timeout: float = 60.0):
    return _ps_bridge(script, timeout)


def windowless_python() -> tuple[str, str]:
    return _windowless()


def task_spec() -> dict:
    _autostart_seams()
    return _autostart_install.task_spec()


def query_task():
    _autostart_seams()
    return _autostart_install.query_task()


def verify_task(spec: dict) -> list[str]:
    _autostart_seams()
    return _autostart_install.verify_task(spec)


def print_spec(spec: dict) -> None:
    _autostart_install.print_spec(spec)


def install_autostart(dry_run: bool = False, backend: str = "") -> int:
    _autostart_seams()
    return _autostart_install.install_autostart(dry_run=dry_run, backend=backend)


def uninstall_autostart(backend: str = "", dry_run: bool = False) -> int:
    _autostart_seams()
    return _autostart_install.uninstall_autostart(backend=backend, dry_run=dry_run)



# --------------------------------------------------------------------- 自检（issue #15 第一笔，A–O 十五项）
DELIVERY_SELFTEST_SRC = r'''
# 自检靶场：全部在 TemporaryDirectory 隔离目录，全程 dry，绝不外发
# 覆盖：A–O 十五项
'''


def _self_fixture(root: Path) -> dict:
    """造一个干净靶场（实现见 `decide_watch_parts.self_rows.build_fixture`）。"""
    cfg = _cfg()
    pm_key = "pm-" + _project_of_repo("owner/neutral_project")
    return _rows.build_fixture(
        root,
        sessions_source=cfg.fixture_sessions_path,
        bind_source=cfg.fixture_bind_path,
        wanted=(pm_key, cfg.supervisor_key, "steward"))


def _cid_head_count(ledger: Path) -> int:
    """一轮之内会**立即发**的条数（实现见 `decide_watch_parts.self_rows`）。"""
    return _rows.cid_head_count(ledger, title_of=_title_of,
                                is_real_delivery=_is_real_delivery)


def _fresh(root: Path, ledger_lines: list[dict] | None = None,
           copy_full_ledger: bool = False, baseline: bool = True) -> dict:
    """重置靶场状态，返回 env 快照（实现见 `decide_watch_parts.self_rows`）。"""
    copy_from = None
    if copy_full_ledger:
        copy_from = _cfg().fixture_ledger_path
        if copy_from is None:
            raise RuntimeError("未注入自检夹具 ledger，拒绝读生产状态")
    return _rows.reset_playground(
        root, ledger_lines=ledger_lines, copy_from=copy_from, baseline=baseline,
        configure=configure, default_state=_default_state,
        save_state=save_delivery_state)


def _worker_row(issue=999, ok=True, **kw):
    """自检台账行（实现见 `decide_watch_parts.self_rows.worker_row`）。"""
    return _rows.worker_row(issue=issue, ok=ok, **kw)


def _selftest_rec(issue, evidence, now, repo="owner/neutral_project"):
    """自检用的完整交付 rec（实现见 `decide_watch_parts.self_rows`）。"""
    return _rows.selftest_rec(issue, evidence, now, repo=repo)


def _append(ledger: Path, row: dict) -> None:
    _rows.append_row(ledger, row)


def _run_tick(dry=True, now=None, **kw) -> dict:
    return delivery_tick(dry=dry, now=now)


def _set_sink(value) -> None:
    """Write the self-test's in-memory sink (the body lives in ``decide_watch_selftest``)."""
    global DELIVERY_SINK
    DELIVERY_SINK = value


def self_test() -> int:
    """The A-T self-test; the assertions live in :mod:`decide_watch_selftest`."""
    from .decide_watch_selftest import run as _run

    return _run(
        _sink=lambda: DELIVERY_SINK,
        _set_sink=_set_sink,
        DELIVERY_BURST_WINDOW_S=DELIVERY_BURST_WINDOW_S,
        DELIVERY_FAKE_PREFIX=DELIVERY_FAKE_PREFIX,
        DELIVERY_MAX_PER_DAY=DELIVERY_MAX_PER_DAY,
        DELIVERY_PENDING_MAX=DELIVERY_PENDING_MAX,
        EXIT_FIXTURE_INVALID=EXIT_FIXTURE_INVALID,
        EXIT_SELFTEST_FAILED=EXIT_SELFTEST_FAILED,
        _ENQUEUE_IMPL=_ENQUEUE_IMPL,
        _append=_append,
        _append_undelivered=_append_undelivered,
        _cfg=_cfg,
        _cid_head_count=_cid_head_count,
        _date_of=_date_of,
        _fresh=_fresh,
        _project_of_repo=_project_of_repo,
        _prune_pending=_prune_pending,
        _render_burst=_render_burst,
        _run_tick=_run_tick,
        _self_fixture=_self_fixture,
        _selftest_rec=_selftest_rec,
        _sid_of=_sid_of,
        _worker_row=_worker_row,
        check_pending=check_pending,
        configure=configure,
        delivery_log=delivery_log,
        delivery_notify=delivery_notify,
        enqueue_delivery=enqueue_delivery,
        gate_allow_send=gate_allow_send,
        gate_check=gate_check,
        gate_fixture=gate_fixture,
        gate_sink=gate_sink,
        load_delivery_state=load_delivery_state,
        main=main,
        print_send_mode=print_send_mode,
        resolve_recipients=resolve_recipients,
        retry_undelivered=retry_undelivered,
        scan_deliveries=scan_deliveries,
        send_mode=send_mode,
        stats_roll=stats_roll,
    )


if __name__ == "__main__":
    raise SystemExit(main())
else:
    _bind_liveness()
