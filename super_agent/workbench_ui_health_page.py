"""The ``/health`` page: four blocks, each with a verdict colour (#150 C1–C4).

Why a separate module
---------------------
:mod:`super_agent.workbench_ui_page` holds the deployment pages and
:mod:`super_agent.workbench_ui_home_page` the "what needs me" page. This one has
its own dominance rules — a red box and **no numbers** when a file could not be
read, 「未读到」 instead of a zero, a yellow row for "the config is newer than the
process" — and folding it into either would put three subjects in one file.

Four rules decide the markup.

**Colour is never the only carrier.** Every coloured block also carries a word
(「降级」「心跳过期」「改了没重启」「未读到」) and, for the unreadable case, a
``role="alert"`` section with its own heading. Criterion 2 says ``degraded=true``
must not read as green; a reader who cannot see colour must still be able to tell.

**A missing file prints「未读到」and no number.** Criterion 5's example is ``pid
0``: a table cell that shows ``0`` for "could not read" is a lie that survives
every screenshot. ``None`` renders as ``—``.

**The session table says what it cannot answer.** ``sessions.json`` has no
liveness field, so the block carries the caveat above the table rather than a
footnote under it — and it names the reason (the file is not rewritten when a
session ends), not just the disclaimer.

**Nothing here decides.** ``engine_level()``, ``commit_check()`` and the block
``ok`` flags are all computed in :mod:`super_agent.workbench_ui_health`; this
module maps a decided level to a class name.
"""
from __future__ import annotations

import html

from .workbench_ui_page import kv, page, table, warnings
from .workbench_ui_shell import UNKNOWN, refusal

#: ``level -> (class, 标签)``. The word is not decorative: it is what a reader
#: who cannot see the colour reads instead.
LEVELS = {
    "ok": ("state--ok", "正常"),
    "warn": ("state--warn", "需要留意"),
    "bad": ("state--bad", "异常"),
    "unknown": ("state--unknown", "未读到"),
}

#: ``verdict -> (标签, 一句话)``, the engine's own five states.
VERDICTS = {
    "healthy": ("正常", "进程活着、心跳新鲜、未降级"),
    "degraded": ("降级", "进程活着，但引擎自报 degraded"),
    "stalled": ("心跳过期", "进程在，但 last_loop_at 超过 5 分钟：按 §8 视为僵死"),
    "dead": ("未运行", "pid 不响应，或没有可读的 health.json"),
    "stopped": ("已停止", "phase=stopped：正常停止，不是崩溃"),
    "failed": ("失败停止", "进程已停止，但最后错误仍需处理"),
    "unknown": ("未知", "配置读不出，无法判断"),
}

#: ``comparison -> 标签``; ``unavailable`` is a first-class answer, not a failure.
COMPARISONS = {"match": "与 HEAD 一致", "different": "与 HEAD 不一致",
               "unavailable": "无法比较"}

def render_health(view: dict) -> str:
    """The health page: engine, rotation, heartbeats, sessions."""
    title = "健康"
    if not view.get("ok"):
        return page(title, _refusal(list(view.get("errors") or [])), here="health")
    body = [warnings(view.get("warnings") or [])]
    body.append(_engine(view["engine"]))
    body.append(_heartbeats(view["heartbeats"]))
    body.append(_rotations(view["rotations"]))
    body.append(_sessions(view["sessions"]))
    return page(title, "".join(body), here="health")


def _problem(text: str) -> str:
    """The reason a block could not be read, as a paragraph.

    **Not** ``warnings(lines, level=...)``: that helper hard-codes
    ``id="warn-<level>"``, and four blocks on this page would then publish four
    sections with the same id — every ``aria-labelledby`` pointing at it resolves
    to the first, so three blocks would announce the wrong reason. The block
    itself carries the alert role and the heading; this is only its text.
    """
    return f'<p class="empty">{html.escape(text)}</p>'


def _refusal(lines: list[str]) -> str:
    """This page's refusal box: one heading word differs from the others.

    「不显示任何数字」 rather than 「不显示计数」 because this page prints sizes and
    ages too, and a reader who was told only the counts are missing would take
    the rest of the page as measured.
    """
    return refusal("", lines, heading="读取失败，不显示任何数字", tail=(
        "<p>本页不发明数：读不到的源与「确实是 0」必须长得不一样。"
        "修好后刷新即可，服务不用重启。</p>"))


def _section(level: str, heading: str, inner: str, *, extra: str = "") -> str:
    """One block with its verdict colour and its word.

    The word sits in the heading, so a screen reader announces 「引擎 异常」 and a
    monochrome print still says which block is wrong.

    ``role="alert"`` is added for the two levels a reader must not scroll past:
    「异常」 and 「未读到」. Criterion 5 asks for the second to be **red**, not a
    grey note — a file that could not be read leaves the page unable to say
    anything, which is as urgent as a wrong value and easier to miss.
    """
    cls, word = LEVELS.get(str(level), LEVELS["unknown"])
    label = html.escape(extra or heading)
    flag = "" if str(level) == "ok" else f'<span class="state">（{html.escape(word)}）</span>'
    role = ' role="alert"' if str(level) in ("bad", "unknown") else ""
    return (f'<section class="block {cls}" aria-labelledby="{label}"{role}>'
            f'<h2 id="{label}">{html.escape(heading)}{flag}</h2>'
            f"{inner}</section>")


# ---------------------------------------------------------------------- C1 engine
def _engine(engine: dict) -> str:
    if not engine.get("found"):
        problem = str(engine.get("problem") or "health.json 读不到或为空")
        return _section("unknown", "引擎", _problem(problem), extra="engine")
    label, reading = VERDICTS.get(str(engine.get("verdict")), VERDICTS["unknown"])
    age = engine.get("last_loop_age_s")
    rows = [
        ("状态", f"{label} — {reading}"),
        ("pid", str(engine.get("pid") or UNKNOWN)),
        ("启动时间", str(engine.get("started_at") or UNKNOWN)),
        ("最近一轮", (f"{engine.get('last_loop_at') or UNKNOWN}"
                     f"（{_age(age)}）")),
        ("模式", str(engine.get("mode") or UNKNOWN)),
        ("活动 Assignment", _count(engine.get("active_assignments"))),
        ("代码提交", _commit_text(engine)),
        ("配置", _config_text(engine.get("config") or {})),
        ("last_error", str(engine.get("last_error") or "") or "（无）"),
    ]
    notes = [str((engine.get("config") or {}).get("problem") or ""),
             str((engine.get("commit") or {}).get("hint") or ""),
             str(engine.get("last_error") or "")]
    inner = [warnings([note for note in notes if note], level="原因")]
    inner.append(kv(rows))
    inner.append(
        '<p class="hint">「最近一轮」超过 5 分钟即判异常，不看 running：'
        "崩溃的引擎会把 running=true 留在 health.json 里。</p>")
    return _section(engine.get("level"), "引擎", "".join(inner), extra="engine")


def _age(seconds) -> str:
    """Seconds as a short phrase; ``None`` prints 「—」, never 「0 秒」."""
    if seconds is None:
        return UNKNOWN
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return UNKNOWN
    if value < 90:
        return f"{value:.0f} 秒前"
    if value < 5400:
        return f"{value / 60:.0f} 分钟前"
    return f"{value / 3600:.1f} 小时前"


def _count(value) -> str:
    """A count as text, or 「—」 when there is none.

    ``str(None)`` prints ``None``, so the old call rendered a missing
    ``active_assignments`` as the word ``None`` inside a table that otherwise
    says 「—」 for every unknown (QA 7274062593 P2-2). ``0`` is a real answer and
    stays ``"0"``: the point is to keep "none recorded" and "zero recorded"
    visibly apart, which is criterion 5's rule applied to a number.
    """
    if value is None or value == "" or isinstance(value, bool):
        return UNKNOWN
    return str(value)


def _commit_text(engine: dict) -> str:
    check = engine.get("commit") or {}
    running = str(engine.get("code_commit") or "") or UNKNOWN
    note = COMPARISONS.get(str(check.get("comparison")), UNKNOWN)
    head = str(check.get("head") or "") or UNKNOWN
    hint = str(check.get("hint") or "")
    text = f"进程 {running} / HEAD {head} — {note}"
    return text + (f"（{hint}）" if hint else "")


def _config_text(config: dict) -> str:
    if config.get("restart_pending") is None:
        return f"{config.get('path') or UNKNOWN} — {config.get('problem') or UNKNOWN}"
    stamp = f"{config.get('path') or UNKNOWN}，改于 {config.get('mtime') or UNKNOWN}"
    if config.get("restart_pending"):
        return stamp + " —— 改了没重启：配置比进程新，当前进程仍在用旧配置"
    return stamp + "（不比进程新）"


# ------------------------------------------------------------------ C4 heartbeats
def _heartbeats(block: dict) -> str:
    if not block.get("ok"):
        return _section("unknown", "心跳",
                        _problem(block.get("problem") or "heartbeat/ 未读到"),
                        extra="heartbeat")
    rows = []
    level = "ok"
    for row in block["rows"]:
        if not row["found"]:
            level = _worse(level, "bad")
            rows.append([html.escape(row["name"]),
                         html.escape(row["problem"] or UNKNOWN),
                         UNKNOWN, UNKNOWN, "未读到"])
            continue
        cell_pid = str(row["pid"]) if row["pid"] is not None else UNKNOWN
        if row["pid_matches"] is False:
            level = _worse(level, "bad")
            mark = "红色：不是当前引擎的 pid"
        elif row["pid_matches"] is None:
            level = _worse(level, "warn")
            mark = "无法比较 pid"
        else:
            mark = "与引擎一致"
        rows.append([html.escape(row["name"]), html.escape(row["iso"] or UNKNOWN),
                     _age(row["age_s"]), cell_pid, mark])
    inner = [(f'<p class="hint">目录：{html.escape(block["dir"])}；'
              "心跳是文件，比进程活得久——pid 对不上说明写它的进程已经没了。</p>")]
    inner.append(table(["心跳", "iso", "距今", "pid", "pid 判定"], rows,
                       caption="监护方心跳", empty="没有可读的心跳文件"))
    return _section(level, "心跳", "".join(inner), extra="heartbeat")


def _worse(current: str, candidate: str) -> str:
    """The more severe of two levels; ``bad`` > ``warn`` > ``ok``."""
    order = {"ok": 0, "warn": 1, "bad": 2, "unknown": 1}
    return candidate if order.get(candidate, 0) > order.get(current, 0) else current


# ------------------------------------------------------------------- C3 rotations
def _rotations(block: dict) -> str:
    if not block.get("ok"):
        return _section("unknown", "换血",
                        _problem(block.get("problem") or "events.jsonl 未读到"),
                        extra="rotation")
    inner = [('<p class="hint">显示的是上次换血当时的水位，非实时：'
              "逐会话查 ctx 要对每个会话发一次请求，本页不做。</p>")]
    rows = []
    level = "ok"
    for row in block["rows"]:
        if not row["ok"]:
            level = "warn"
            rows.append([html.escape(row["key"]), UNKNOWN, UNKNOWN, UNKNOWN,
                         html.escape(row["problem"])])
            continue
        rows.append([html.escape(row["key"]), html.escape(row["role"] or UNKNOWN),
                     html.escape(row["ordered_at"] or UNKNOWN),
                     html.escape(row["old_ctx"] or UNKNOWN),
                     html.escape(row["new_ctx"] or UNKNOWN)])
    inner.append(table(["会话键", "角色", "上次换血", "旧 ctx", "新 ctx"], rows,
                       caption="换血记录", empty="event 流里没有 session.rotated：无记录"))
    return _section(level, "换血", "".join(inner), extra="rotation")


# -------------------------------------------------------------------- C2 sessions
def _sessions(block: dict) -> str:
    if not block.get("ok"):
        return _section("unknown", "会话",
                        _problem(block.get("problem") or "sessions.json 未读到"),
                        extra="session")
    total = block["total"]
    inner = [('<p class="hint">本页不判断存活：sessions.json 只有 id／updated／note，'
              "会话结束时这个文件不会更新，所以「最近更新」不等于「还活着」。"
              "要判忙闲得逐个会话查状态，本页不做。</p>"),
             (f'<p class="hint">台账：{html.escape(block["path"])}'
              f'（{total} 个会话）</p>')]
    rows = [[html.escape(row["key"]), html.escape(row["sid8"] or UNKNOWN),
             html.escape(row["updated"] or UNKNOWN),
             html.escape(row["note"] or "")]
            for row in block["rows"]]
    inner.append(table(["会话键", "sid 前 8 位", "updated", "备注"], rows,
                       caption="会话台账", empty="sessions.json 里没有会话"))
    return _section("ok", "会话", "".join(inner), extra="session")


__all__ = ["COMPARISONS", "LEVELS", "UNKNOWN", "VERDICTS", "render_health"]
