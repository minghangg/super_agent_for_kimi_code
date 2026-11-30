"""The delivery alert strip: what the delivery watch could not deliver (#149 B4).

Why this module exists
----------------------
``decide_watch`` writes ``delivery_watch_state.json`` every tick, and nothing a
person looks at ever read it. The failure it hides is not exotic: on 2026-11-29
a breaker held #81's M3 delivery notice for 203 minutes, the PM was never
woken, and the only way to notice was to open the JSON by hand. The scout's
report (cid 7252925671, B4) asks for that one number on the front page.

Three shapes matter, and each is a place an eager version goes wrong:

* ``pending`` is a **dict** (``dl_id -> record``), not an int. ``len()`` is the
  count; reading it as a number prints ``None``.
* ``stats["undelivered"]`` is **today's cumulative counter**, not "how many are
  waiting right now". The page writes both, separately labelled, because one
  sentence for two facts is how a reader concludes the queue is empty.
* ``delivery_undelivered.log`` **may not exist**. Missing is「无记录」— not an
  exception, and not "0 failures". A file that is absent and a file that is
  empty are different facts about a deployment.

Thresholds are not invented here: they are ``decide_watch``'s own
(``DELIVERY_MAX_PER_DAY`` is one day's whole delivery budget, and
``DELIVERY_PENDING_MAX`` is where pruning starts). Reusing them is the only way
the page and the sender cannot disagree about what "too many" means.

Nothing here writes. The state file is opened read-only, and the log is read
through a streaming count so a long file does not become a page-sized string.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import delivery_counters, envelope_unknown, timefmt, workbench_ui_config

#: The two files ``decide_watch`` owns. Names, not paths: the directory comes
#: from :func:`workbench_ui_config.runtime_dirs`, which is also how the health
#: snapshot and the assignment ledger find theirs.
STATE_NAME = "delivery_watch_state.json"
LOG_NAME = "delivery_undelivered.log"

_ABSENT = "状态文件不存在：投递监视器未启动，或还没建立基线"


def thresholds() -> int:
    """``DELIVERY_PENDING_MAX`` — the queue's own pruning ceiling.

    One number, because ``pending`` has one dimension: it is the **global**
    queue of reminders waiting for a receipt, and ``DELIVERY_PENDING_MAX`` is
    the constant ``decide_watch`` defines for exactly this queue (its comment:
    「已升级的 pending 只保留最近 200 条」).

    ``DELIVERY_MAX_PER_DAY`` is deliberately **not** used here, and that is the
    correction QA 7257200648 asked for: that constant is one *thread's* daily
    delivery budget (「任何单一天 20 条提醒都不正常」), and comparing a global
    queue length against a per-thread limit is two units. Measured against the
    live deployment: 31 pending entries, no tripped breaker, no undelivered
    count, no escalation — a healthy queue — and the old ``31 >= 20`` painted it
    red on every visit. An alert that is always red is the same failure as one
    that never fires: the reader learns to ignore it.
    """
    from . import decide_watch as watch

    return int(watch.DELIVERY_PENDING_MAX)


def _first(root, doc, cfg, name: str) -> Path | None:
    """One implementation, in :func:`workbench_ui_config.runtime_file`.

    Kept as a local name because this module's own callers read ``_first`` at
    three sites; the candidate order it used to spell again is the health
    snapshot's and the ledger's, and three copies of it is three chances to
    change one.
    """
    return workbench_ui_config.runtime_file(root, doc, cfg, name)


def state_path(root, doc, cfg) -> Path | None:
    return _first(root, doc, cfg, STATE_NAME)


def log_path(root, doc, cfg) -> Path | None:
    return _first(root, doc, cfg, LOG_NAME)


def alert(root, doc, cfg) -> dict:
    """Everything the strip shows; never raises, never writes.

    ``ok=False`` is reserved for "the file is there but cannot be trusted". A
    missing file is ``found=False`` with a reason, because that is a different
    deployment state: the watch may simply never have run.
    """
    red_at = thresholds()
    out = {"ok": True, "problem": "", "path": "", "found": False,
           "pending": None, "pending_red": False, "pending_red_at": red_at,
           "stats_date": "", "undelivered_today": None,
           "breaker_dropped_today": None, "breaker_dropped_red": False,
           "nudges_today": None, "escalations_today": None,
           "newest": None, "escalated": 0, "breakers": [], "baseline": None,
           "reasons": [], "log": log_state(root, doc, cfg)}
    path = state_path(root, doc, cfg)
    if path is None:
        out["reasons"].append(_ABSENT)
        return out
    out["path"] = workbench_ui_config.relative_to_root(path, root)
    out["found"] = True
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["ok"] = False
        out["problem"] = f"{out['path']} 读不出：{type(exc).__name__}: {exc}"
        return out
    if not isinstance(raw, dict):
        out["ok"] = False
        out["problem"] = f"{out['path']} 顶层不是对象"
        return out
    pending = raw.get("pending")
    if pending is not None and not isinstance(pending, dict):
        out["ok"] = False
        out["problem"] = f"{out['path']} 的 pending 不是对象（形状与 decide_watch 不符）"
        return out
    pending = pending or {}
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    out["pending"] = len(pending)
    out["pending_red"] = len(pending) >= red_at
    out["stats_date"] = str(stats.get("date") or "")
    out["undelivered_today"] = _count(stats.get("undelivered"))
    # #163: 「熔断丢了几条」与 `undelivered`（重试耗尽）是两个事实。键不存在
    # （文件早于 #163）时留 None：页面写「没有这个数」，不写 0。
    out["breaker_dropped_today"] = delivery_counters.breaker_dropped(raw) \
        if "breaker_dropped" in stats else None
    out["breaker_dropped_red"] = bool(out["breaker_dropped_today"])
    # #165: the same rule for the envelope counter. A missing key means the file
    # predates this counter, and the page says UNKNOWN rather than 0.
    out["envelope_mismatch_today"], out["envelope_mismatch_problem"] = \
        envelope_unknown.untrusted_value(raw)
    out["envelope_mismatch_red"] = bool(out["envelope_mismatch_today"])
    if out["breaker_dropped_today"] is None:
        out["reasons"].append(
            "state 的 stats 里没有 breaker_dropped（该文件早于 #163）："
            "熔断丢弃数不可知，不等于 0")
    out["nudges_today"] = _count(stats.get("nudges"))
    out["escalations_today"] = _count(stats.get("escalations"))
    out["escalated"] = sum(1 for rec in pending.values()
                           if isinstance(rec, dict) and rec.get("escalated"))
    out["newest"] = _newest(pending)
    breakers = raw.get("breakers") if isinstance(raw.get("breakers"), dict) else {}
    out["breakers"] = sorted(key for key, value in breakers.items()
                             if isinstance(value, dict) and not value.get("enabled", True))
    out["baseline"] = raw.get("baseline_established") is True
    if out["baseline"] is False:
        out["reasons"].append(
            "state 里 baseline_established 不是 true：下一轮可能重建基线并重放历史")
    return out


def log_state(root, doc, cfg) -> dict:
    """``{path, exists, lines, last, breaker_lines, breaker_last}`` for the queue.

    ``exists=False`` is reported as itself. The scout's note is explicit: this
    file does not exist on the current deployment, and a page that printed
    「0 条失败」for an absent file would be inventing an all-clear.

    ``lines`` counts **retry rows only** (#163): a row carrying ``reason="breaker"``
    is a record of a drop the reader will skip, so folding it into the queue
    count would say the queue holds something it will never send.
    """
    path = log_path(root, doc, cfg)
    if path is None:
        return {"path": "", "exists": False, "lines": 0, "last": "",
                "breaker_lines": 0, "breaker_last": ""}
    rel = workbench_ui_config.relative_to_root(path, root)
    split = delivery_counters.split_log(path)
    out = {"path": rel, "exists": True, "lines": split["lines"],
           "breaker_lines": split["breaker_lines"],
           "last": _last_label(split["last"]) if split["last"] else "",
           "breaker_last": (_last_label(split["breaker_last"])
                            if split["breaker_last"] else "")}
    if split.get("problem"):
        out.update({"lines": 0, "last": "", "breaker_lines": 0, "breaker_last": "",
                    "problem": split["problem"]})
    return out


def _last_label(raw: str) -> str:
    """The readable half of the queue's last record: ``#issue evidence``.

    The record is ``{"t": .., "enqueued_ts": .., "rec": {...}}``; a JSON parse
    failure still leaves the line itself, which is more useful than "损坏".
    """
    try:
        row = json.loads(raw)
    except ValueError:
        return raw[:160]
    if not isinstance(row, dict):
        return raw[:160]
    rec = row.get("rec") if isinstance(row.get("rec"), dict) else {}
    issue = rec.get("issue")
    evidence = str(rec.get("evidence") or "")
    stamp = _stamp(row.get("t"))
    where = f"#{issue}" if issue is not None else ""
    return " ".join(part for part in (stamp, where, evidence) if part) or raw[:160]


def _stamp(value) -> str:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return ""
    from datetime import datetime, timezone

    return timefmt.local(datetime.fromtimestamp(seconds, tz=timezone.utc)
                         .isoformat(timespec="seconds"))


def _count(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _newest(pending: dict) -> dict | None:
    """The pending entry nudged most recently: the「最近一条」the strip names."""
    best, best_ts = None, None
    for key, rec in pending.items():
        if not isinstance(rec, dict):
            continue
        try:
            moment = float(rec.get("nudge_ts") or 0)
        except (TypeError, ValueError):
            continue
        if best_ts is None or moment > best_ts:
            best, best_ts = (key, rec), moment
    if best is None:
        return None
    key, rec = best
    return {"id": str(key), "repo": str(rec.get("repo") or ""),
            "project": str(rec.get("project") or ""),
            "issue": rec.get("issue"),
            "evidence": str(rec.get("evidence") or ""),
            "at": _stamp(rec.get("nudge_ts")),
            "escalated": bool(rec.get("escalated"))}


__all__ = ["LOG_NAME", "STATE_NAME", "alert", "log_path", "log_state", "state_path",
           "thresholds"]
