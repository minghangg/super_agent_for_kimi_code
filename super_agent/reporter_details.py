"""The Reporter's second screen: counts, guards and storage.

Split out of ``reporter_render`` (#144) to keep that module under the 300-line
rule, and the seam is a real one: the first screen answers "what needs doing
now", this one answers "what does the machine look like". Nothing here decides
anything - every fact arrives in the ``report`` dict.

**Every timestamp printed here goes through** :func:`timefmt.local`; storage
stays UTC (#144).
"""
from __future__ import annotations

from . import timefmt

from .reporter_text import _esc


def _health_line(engine_state: dict, tz: str | None = None) -> str:
    snap = engine_state.get("health") or {}
    state = snap.get("state")
    if state == "ok":
        text = (f"ok（phase={snap.get('phase')} · running={snap.get('running')} · "
                f"last_loop={timefmt.local(snap.get('last_loop_at'), tz) or '-'}")
        if snap.get("degraded"):
            text += f" · 降级: {snap.get('last_error') or '未说明'}"
        return text + "）"
    if state == "missing":
        return "缺失（health.json 不存在 ⇒ 引擎从未写过健康快照）"
    return f"坏（{snap.get('detail') or 'health.json 不可读'}）"


def _render_details(report: dict, tz: str | None = None) -> list[str]:
    out = ['<details class="card details">',
           "<summary>二级：统计与守护</summary>",
           '<h3 id="projects-title">项目概览（只给计数与项目名）</h3>',
           '<ul class="plain" aria-labelledby="projects-title">']
    projects = report.get("projects") or []
    if not projects:
        out.append("  <li>未登记项目</li>")
    for row in projects:
        out.append(f'  <li>{_esc(row["name"])} · 工单 {int(row["issues"])} · '
                   f'活跃 {int(row["active"])}</li>')
    out.append("</ul>")
    out.append('<h3 id="engine-title">引擎与守护</h3>')
    out.append('<dl class="facts" aria-labelledby="engine-title">')
    engine = report.get("engine") or {}
    out.append("<dt>健康快照</dt>"
               f"<dd>{_esc(_health_line(engine, tz))}</dd>")
    out.append(f"<dt>pid 锁</dt><dd>{'存在' if engine.get('pid_lock') else '缺失'}</dd>")
    beat = engine.get("heartbeat") or {}
    if beat:
        out.append(f"<dt>心跳</dt><dd>round={_esc(beat.get('round'))} · "
                   f"ok={_esc(beat.get('ok'))} · "
                   f"at={_esc(timefmt.local(beat.get('ts'), tz) or '-')}</dd>")
    else:
        out.append("<dt>心跳</dt><dd>无</dd>")
    actions = engine.get("external_actions")
    out.append(f"<dt>外部动作累计</dt>"
               f"<dd>{'未知' if actions is None else int(actions)}</dd>")
    counts = engine.get("outbox")
    if counts is None:
        out.append("<dt>outbox 未完成动作</dt>"
                   "<dd>未知（outbox_state.json 不可读）</dd>")
    else:
        text = " · ".join(f"{_esc(k)}={int(v)}" for k, v in sorted(counts.items()))
        out.append(f"<dt>outbox 未完成动作</dt><dd>{text or '0'}</dd>")
    stuck = engine.get("stuck")
    out.append(f"<dt>超时未完成</dt>"
               f"<dd>{'未知' if stuck is None else int(stuck)}</dd>")
    # #163: 熔断丢弃是「发出去了没有」之外的第三种事实。``None`` 表示读不出，
    # 不能渲染成 0——那正是本单要修的那类谎。
    dropped = report.get("breaker_dropped") or {}
    out.append("<dt>今日熔断丢弃</dt>"
               f"<dd>{'未知（' + _esc(dropped.get('problem')) + '）' if dropped.get('value') is None else int(dropped['value'])}</dd>")
    out.append("</dl>")
    backlog = report.get("backlog") or {}
    out.append('<h3 id="backlog-title">运行积压</h3>')
    out.append('<dl class="facts" aria-labelledby="backlog-title">')
    out.append(f"<dt>待人工唯一项</dt><dd>{int(backlog.get('unique') or 0)}"
               f"（原始行 {int(backlog.get('raw') or 0)}）</dd>")
    # ``oldest_at`` is a date bucket when the rows carry a date only: printing
    # "11-01 08:00" for it would invent a time of day that was never stored.
    oldest = str(backlog.get("oldest_at") or "")
    shown = oldest if "T" not in oldest else timefmt.local(oldest, tz)
    out.append(f"<dt>最老待人工</dt><dd>{_esc(shown or '无')}</dd>")
    out.append(f"<dt>非终态 Assignment</dt><dd>{int(backlog.get('nonterminal') or 0)}</dd>")
    status_counts = backlog.get("status_counts") or {}
    out.append(f"<dt>状态分布</dt><dd>{_esc(' · '.join(f'{k}={v}' for k, v in sorted(status_counts.items())) or '无')}</dd>")
    reasons = backlog.get("reasons") or []
    reason_text = " · ".join("{}={}".format(row["reason"], row["count"])
                             for row in reasons)
    out.append(f"<dt>原因聚合</dt><dd>{_esc(reason_text or '无')}</dd>")
    out.append("</dl>")
    out.append('<h3 id="storage-title">存储</h3>')
    storage = report.get("storage") or {}

    def size(value):
        return "缺失" if value is None else f"{int(value)} 字节"

    out.append('<dl class="facts" aria-labelledby="storage-title">')
    out.append(f"<dt>状态目录</dt><dd><code>{_esc(storage.get('state_dir'))}</code></dd>")
    out.append(f"<dt>index.json</dt><dd>{size(storage.get('index_bytes'))}</dd>")
    out.append("<dt>outbox_state.json</dt>"
               f"<dd>{size(storage.get('outbox_state_bytes'))}</dd>")
    out.append(f"<dt>events.jsonl</dt>"
               f"<dd>{int(storage.get('events_lines') or 0)} 行</dd>")
    out.append(f"<dt>outbox.jsonl</dt>"
               f"<dd>{int(storage.get('outbox_lines') or 0)} 行</dd>")
    out.append(f"<dt>cursor.json</dt>"
               f"<dd>{int(storage.get('cursor_issues') or 0)} 个游标</dd>")
    out.append("<dt>allowlist.last-good</dt>"
               f"<dd>{'存在' if storage.get('allowlist_cache') else '缺失'}</dd>")
    out.append("</dl>")
    for warning in report.get("warnings") or []:
        out.append(f'<p class="warn">WARN {_esc(warning)}</p>')
    out.append("</details>")
    return out
