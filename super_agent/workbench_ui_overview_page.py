"""Markup for the global overview (#177 W2): four sections, no new styles.

Why a module of its own
-----------------------
``/`` answers 「现在什么需要我」 and carries four blocks of its own. Adding a
screen that answers 「全局全项目近期发生了什么」 would put two questions and
eight blocks in one file — the split this repository asks for rather than a
fragment (§3.2: one subject, its own cases).

**Every class here already exists in the base stylesheet** (#175 criterion 2):
``table`` is an element rule, the verdict blocks are ``section.block`` with a
``state--*`` modifier, and a count is a ``span.chip``. A page that invented a
``card`` class would fail ``tests/test_workbench_ui_base.py``, which is the
guard that exists so styling cannot be re-scattered per page.

Three empty states, told apart by markup and wording, never by colour alone
(#155):

* ``<section class="error" role="alert">`` — the read failed; reason printed,
  **no number**;
* ``<p class="empty">`` — the read worked and there is nothing;
* ``<span class="none">—</span>`` — this one value could not be computed.

The two facts this page is most likely to overstate are handled explicitly:
the activity windows carry the reach of the bounded read (a seven-day count is
only a seven-day count when the read got that far), and the L3 debt row prints
「未知」 with its reason because ``monitor.log`` has no field to count.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from .workbench_ui_page import kv, page, table, warnings
from .workbench_ui_shell import UNKNOWN, refusal

#: The four in-flight columns plus the two facts about the assignment itself.
INFLIGHT_HEADERS = ["单号", "项目", "阶段", "在谁手上", "停留", "更新"]

#: The activity families in the order the ticket names them, and the word each
#: one is counted under. The keys are the view's, not new names.
FAMILY_TITLES = (("closed", "收口"), ("rejected", "退回"), ("arbitrations", "仲裁"),
                 ("rotated", "换血"))


def render_overview(view: dict) -> str:
    """The overview page: four sections, each failing independently."""
    title = "总体概览"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="overview")
    body = [warnings(view.get("warnings") or [])]
    body.append(_inflight(view["inflight"]))
    body.append(_activity(view["activity"]))
    body.append(_health(view["health"]))
    body.append(_projects(view))
    return page(title, "".join(body), here="overview")


# ------------------------------------------------------------------ in flight
def _inflight(found: dict) -> str:
    """Every live assignment, longest quiet first."""
    head = "<h2>在飞总览</h2>"
    if not found.get("ok"):
        return head + refusal("在飞总览", [found.get("problem") or "台账读不出"],
                              heading="在飞单读不出，不显示任何数字",
                              hint="读不到台账不等于没有在飞单。")
    total = found.get("total")
    note = (f'<p class="hint">共 <span class="chip">{total}</span> 条非终态 assignment'
            f'（{html.escape(found.get("path") or "")}）。'
            "「在飞」按 assignment 计，与引擎 health.json 的 active_assignments 同口径；"
            "已关单的行即使状态没变也不再计入（关单写 archived_at）。</p>")
    if not found.get("rows"):
        return head + note + '<p class="empty">无记录：当前没有在飞 assignment。</p>'
    cells = [[_issue(item), html.escape(item["repo"] or UNKNOWN),
              html.escape(item["state_label"]),
              _hands(item), _duration(item.get("quiet_s")),
              html.escape(item["updated_local"]) or UNKNOWN]
             for item in found["rows"]]
    out = head + note + table(INFLIGHT_HEADERS, cells, caption="在飞 assignment",
                              empty="无记录")
    if found.get("truncated"):
        out += (f'<p class="hint">只显示停留最久的 {found["shown"]} 条；'
                f'另有 {found["truncated"]} 条未显示。完整表在 '
                '<a href="/projects">项目</a> 页。</p>')
    return out


def _issue(item: dict) -> str:
    """The issue number, linked to its timeline; the thread when it has no number."""
    thread = str(item.get("thread") or "")
    if item.get("issue") is None:
        return html.escape(thread) or f'<span class="none">{UNKNOWN}</span>'
    label = f'#{int(item["issue"])}'
    if not thread:
        return html.escape(label)
    href = html.escape(query_mod.timeline_href(thread))
    return f'<a href="{href}">{html.escape(label)}</a>'


def _hands(item: dict) -> str:
    """Whose hands: the session key, or the fact that none is bound."""
    key = str(item.get("session_key") or "")
    role = html.escape(item.get("role") or "")
    if not key:
        return role + ' <span class="none">未绑定会话</span>'
    return f'{role} <code>{html.escape(key)}</code>'


# ------------------------------------------------------------------- activity
def _activity(found: dict) -> str:
    """Two windows of closes, returns, arbitrations and rotations."""
    head = "<h2>近期动态</h2>"
    if not found.get("ok"):
        return head + refusal("近期动态", [found.get("problem") or "事件流读不出"],
                              heading="事件流读不出，不显示任何计数",
                              hint="读不到事件流不等于「这段时间什么都没发生」。")
    body = [head, _reach(found)]
    for window in found.get("windows") or []:
        body.append(_window(window))
    arbitrations = found.get("arbitrations") or {}
    if not arbitrations.get("ok"):
        body.append(warnings(
            [(f"仲裁数不可信：{arbitrations.get('problem') or '读不出 pm_frames'}。"
              "这一项显示「—」，不是 0。")], level="仲裁"))
    return "".join(body)


def _reach(found: dict) -> str:
    """How far back the read actually got — the claim behind every window."""
    path = html.escape(found.get("path") or "")
    oldest = found.get("oldest_at") or ""
    scanned = found.get("scanned")
    if found.get("complete"):
        return (f'<p class="hint">来源 {path}：读到全部 {scanned} 条事件，'
                f'最早一条 {html.escape(oldest) or "未知"}。</p>')
    return (f'<p class="hint">来源 {path}：只读到最近 {scanned} 条事件，'
            f'覆盖到 {html.escape(oldest) or "未知"}；更早的不在下面的计数里。</p>')


def _window(window: dict) -> str:
    """One window: four counts over its own rows, then a sample."""
    counts = window.get("counts") or {}
    cells = [[html.escape(title), _num(counts.get(key))]
             for key, title in FAMILY_TITLES]
    body = [(f'<h3>{html.escape(window["title"])}'
             f'（自 {html.escape(window["since_local"]) or UNKNOWN}）</h3>')]
    body.append(table(["类别", "条数"], cells,
                      caption=f'{window["title"]}的四类动态', empty="无记录"))
    notes = []
    if counts.get("arbitrations") is None:
        notes.append("仲裁数读不出（pm_frames 不可读），显示「—」。")
    if window.get("samples"):
        body.append(_samples(window["samples"], window["title"]))
    if notes:
        body.append(warnings(notes, level=f'{window["title"]}缺口'))
    return "".join(body)


def _samples(rows: list[dict], title: str) -> str:
    """The newest few rows behind the counts, so the numbers have names."""
    cells = []
    for row in rows:
        thread = str(row.get("thread") or "")
        label = (f'<a href="{html.escape(query_mod.timeline_href(thread))}">'
                 f"{html.escape(thread)}</a>" if thread
                 else f'<span class="none">{UNKNOWN}</span>')
        cells.append([html.escape(row.get("at_local") or UNKNOWN),
                      html.escape(_family_title(row.get("family"))),
                      label, html.escape(str(row.get("detail") or ""))])
    return (f'<p class="hint">{html.escape(title)}最近的 '
            f'{len(cells)} 条：</p>'
            + table(["时间", "类别", "单", "摘要"], cells,
                    caption=f'{title}的事件样本', empty="无记录"))


def _family_title(key) -> str:
    for name, title in FAMILY_TITLES:
        if name == key:
            return title
    return str(key or "")


# --------------------------------------------------------------------- health
def _health(block: dict) -> str:
    """Three verdict blocks: the engine, the delivery alert, the L3 debt."""
    body = ["<h2>健康角</h2>"]
    body.append(_engine(block.get("engine") or {}))
    body.append(_delivery(block.get("delivery") or {}))
    body.append(_debt(block.get("debt") or {}))
    return "".join(body)


#: ``engine_level`` -> the stylesheet's four state classes. One table, because a
#: second spelling is how a block starts painting one colour for two states.
LEVELS = {"ok": "state--ok", "warn": "state--warn", "bad": "state--bad",
          "unknown": "state--unknown"}

_LEVEL_WORDS = {"ok": "正常", "warn": "需要留意", "bad": "异常", "unknown": "无法判断"}


def _engine(engine: dict) -> str:
    """pid, code commit and the degraded flag, with the one colour verdict."""
    level = str(engine.get("level") or "unknown")
    cls = LEVELS.get(level, LEVELS["unknown"])
    word = _LEVEL_WORDS.get(level, _LEVEL_WORDS["unknown"])
    evidence = dict(engine.get("commit") or {})
    inner = [kv([
        ("引擎 pid", _text(engine.get("pid"))),
        ("模式", _text(engine.get("mode"))),
        ("最近一轮", _text(engine.get("last_loop_at"))),
        ("代码提交", _text(engine.get("code_commit"))),
        ("当前 HEAD", _text(evidence.get("head"))),
        ("是否降级", "是" if engine.get("degraded") else
         ("否" if engine.get("found") else UNKNOWN)),
        ("活动 assignment", _text(engine.get("active_assignments"))),
    ])]
    if evidence.get("hint"):
        inner.append(f'<p class="hint">{html.escape(evidence["hint"])}</p>')
    return _section(cls, "引擎", word, "".join(inner))


def _delivery(alert: dict) -> str:
    """The delivery alert: pending, today's drops, the breaker count."""
    if not alert.get("ok"):
        return _section(
            LEVELS["bad"], "投递告警", "不可信",
            f'<p>{html.escape(str(alert.get("problem") or "状态文件读不出"))}</p>'
            "<p>这一块不给数字：读不到的文件与「没有待投递」必须长得不一样。</p>")
    if not alert.get("found"):
        reasons = "；".join(alert.get("reasons") or ["状态文件不存在"])
        return _section(LEVELS["unknown"], "投递告警", "无记录",
                        f'<p class="empty">无记录：{html.escape(reasons)}</p>')
    red = any(alert.get(key) for key in ("pending_red", "breaker_dropped_red",
                                         "envelope_mismatch_red"))
    level = "bad" if red else "ok"
    word = "异常" if red else "正常"
    inner = [kv([
        ("待投递（等 PM 收据）", _num(alert.get("pending"))),
        ("今日未投递", _num(alert.get("undelivered_today"))),
        ("今日熔断丢弃", _num(alert.get("breaker_dropped_today"))),
        ("统计日期", _text(alert.get("stats_date"))),
    ])]
    if alert.get("breakers"):
        inner.append(warnings(
            ["熔断中的线程：" + "、".join(html.escape(str(x)) for x in alert["breakers"])],
            level="熔断"))
    return _section(LEVELS[level], "投递告警", word, "".join(inner))


def _debt(debt: dict) -> str:
    """The L3 debt row: 「未知」 plus why, never a substring count."""
    reason = str(debt.get("reason") or "")
    inner = kv([("L3 欠账", UNKNOWN)])
    inner += f'<p class="hint">{reason}</p>'
    return _section(LEVELS["unknown"], "L3 欠账", "无法判断", inner)


def _section(cls: str, title: str, word: str, inner: str) -> str:
    """One verdict block: the state in the heading, the class only reinforcing.

    ``cls`` is a ``state--*`` token, so the class attribute interpolates one
    variable rather than spelling a combination: a literal ``block state--bad``
    would make the class scan ask the sheet for a compound rule.
    """
    anchor = f"ov-{abs(hash((title, cls))) % 100000}"
    return (f'<section class="block {cls}" aria-labelledby="{anchor}">'
            f'<h2 id="{anchor}">{html.escape(title)}'
            f'<span class="state">（{html.escape(word)}）</span></h2>'
            f"{inner}</section>")


# ------------------------------------------------------------------- projects
def _projects(view: dict) -> str:
    """One row per configured project, then the held set and its caveats."""
    body = ["<h2>项目</h2>"]
    held = view.get("held") or {}
    body.append(_held_note(held))
    rows = []
    for row in view.get("projects") or []:
        rows.append([_project_link(row), html.escape(row.get("repo") or UNKNOWN),
                     _num(row.get("in_flight")), _held_cell(held, row),
                     html.escape(row.get("last_activity") or "") or
                     f'<span class="none">{UNKNOWN}</span>'])
    body.append(table(["项目", "repo", "在飞", "挂起", "最近活动"], rows,
                      caption="项目概览", empty="allowlist 里没有项目"))
    if view.get("unattributed"):
        body.append(warnings(
            [(f"{view['unattributed']} 条在飞 assignment 的 thread 不指向任何已列项目"
              "（未计入上表）")], level="未归属"))
    return "".join(body)


def _project_link(row: dict) -> str:
    href = html.escape(query_mod.project_href(row.get("name") or ""))
    return f'<a href="{href}">{html.escape(row.get("name") or "")}</a>'


def _held_cell(held: dict, row: dict) -> str:
    """How many held issues this project has, or 「—」 when it cannot be told."""
    if not held.get("ok"):
        return f'<span class="none">{UNKNOWN}</span>'
    repo = str(row.get("repo") or "").lower()
    if not repo:
        return f'<span class="none">{UNKNOWN}</span>'
    return _num((held.get("by_repo") or {}).get(repo))


def _held_note(held: dict) -> str:
    """What the held count is, as of when, and what it cannot see.

    The count comes from the label cache, which the engine writes on each
    listing refresh and which carries **no repository dimension** — it holds
    the repository that was refreshed last. So a held issue with no record in
    the ledger or the index cannot be attributed, and this page says so instead
    of splitting it across projects.
    """
    if not held.get("ok"):
        return warnings([(f"挂起数不可信：{held.get('problem') or '标签缓存读不出'}。"
                         "这一列显示「—」，不是 0。")], level="挂起")
    total = held.get("total")
    at = held.get("at") or "未知时间"
    parts = [(f"挂起（stage:on-hold）共 <span class=\"chip\">"
              f"{_num(total)}</span> 张，标签缓存取自 {html.escape(at)}。")]
    unattributed = held.get("unattributed")
    if unattributed:
        parts.append(f"其中 {int(unattributed)} 张在台账与 index.issues 里都没有记录，"
                     "归属不了哪个项目，未计入上表——"
                     "标签缓存只保存最近一次刷新过的那个仓库。")
    return f'<p class="hint">{"".join(parts)}</p>'


# ----------------------------------------------------------------- formatting
def _duration(seconds) -> str:
    """A quiet time as a short phrase; ``None`` prints 「—」, never 「0 秒」.

    Local rather than shared with ``workbench_ui_health_page._age``: that one
    stops at 「小时」 and this one needs days, because an assignment can sit for
    a week. Folding them would change what an existing page prints.
    """
    if seconds is None:
        return f'<span class="none">{UNKNOWN}</span>'
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return f'<span class="none">{UNKNOWN}</span>'
    if value < 90:
        return f"{value:.0f} 秒"
    if value < 5400:
        return f"{value / 60:.0f} 分"
    if value < 172800:
        return f"{value / 3600:.1f} 小时"
    return f"{value / 86400:.1f} 天"


def _num(value) -> str:
    """A count, or 「—」. ``0`` stays ``"0"``: none recorded and zero differ."""
    if value is None or value == "" or isinstance(value, bool):
        return f'<span class="none">{UNKNOWN}</span>'
    return str(int(value))


def _text(value) -> str:
    """A field as text, 「—」 when absent — never the word ``None``."""
    if value is None or value == "" or isinstance(value, bool):
        return UNKNOWN
    return html.escape(str(value))


__all__ = ["FAMILY_TITLES", "INFLIGHT_HEADERS", "LEVELS", "render_overview"]
