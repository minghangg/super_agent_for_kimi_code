"""The home page markup: three buckets and the delivery strip (#149 B1/B2/B4).

Why a separate module
---------------------
:mod:`super_agent.workbench_ui_page` holds the deployment pages — root, revision,
engine verdict, backups. The home page now answers a different question, with its
own dominance rules (a red box and **no number** when the reporter could not
read; 「无记录」for a file that has never existed; a link only when the issue key
really names a repository). Folding that in would put two subjects in one file.

Three empty states, kept distinct by markup rather than colour alone:

* ``<section class="error" role="alert">`` — the read failed; the reason is
  printed and no count is shown (#149 criteria 2 and 3);
* ``<p class="empty">`` — the read succeeded and nothing is waiting;
* ``<p class="hint">未知</p>`` inside a bucket header — this bucket alone could
  not be counted.

Every value is escaped here. The only attribute built from data is the issue
link, and it is skipped entirely unless :func:`workbench_ui_home.issue_url`
produced something.
"""
from __future__ import annotations

import html

from . import workbench_ui_envelope as envelope_strip
from .workbench_ui_home import BUCKETS
from .workbench_ui_page import kv, page, table, warnings
from .workbench_ui_shell import UNKNOWN, refusal

#: ``category -> title``, from the one table that also feeds the bucket headings.
#: Two spellings of a label is how a page starts describing one bucket two ways.
BUCKET_TITLES = {category: title for _key, category, title in BUCKETS}

#: Rows printed per bucket before the page defers to the full reporter.
ROW_LIMIT = 50

_STATUS_TEXT = {
    "action": "有需要处理的事项",
    "none": "读到的源里没有待处理事项",
    "unknown": "源不可读，计数不可信",
}


def render_home(view: dict) -> str:
    """The front page: what needs me, who is on it, and what did not deliver."""
    title = "现在什么需要我"
    if not view.get("ok"):
        return page(title, _refusal(list(view.get("errors") or [])), here="home")
    body = [warnings(view.get("warnings") or [])]
    body.append(_delivery(view["delivery"]))
    body.append(_status(view))
    for bucket in view["buckets"]:
        body.append(_bucket(bucket, known=view["buckets_known"], tz=view.get("display_tz")))
    body.append(_departed(view))
    body.append(_second_screen(view["second_screen"], known=view["index_ok"]))
    return page(title, "".join(body), here="home")


def _refusal(lines: list[str]) -> str:
    # The last sentence is this page's own: the sources it reads are files the
    # engine writes, so a fix is a fix to a source and needs no service restart.
    return refusal("", lines, tail=(
        "<p>首页不给数字：读不到的源与「确实没有」在页面上必须长得不一样。"
        "修好后刷新即可，服务不用重启。</p>"))


def _status(view: dict) -> str:
    """The one line that says whether the numbers below mean anything.

    ``unknown`` is rendered as a red ``role="alert"`` box, not as a warning
    paragraph (#149 criteria 2 and 3): "the source could not be read" and "the
    source was read and nothing is waiting" must not look alike, and colour is
    only the second carrier — the box has its own heading and ``role``.
    """
    status = view.get("status") or "unknown"
    label = _STATUS_TEXT.get(status, _STATUS_TEXT["unknown"])
    total = view.get("total")
    counts = view.get("counts") or {}
    parts = []
    if total is None:
        head = (f'<section class="error" role="alert" aria-labelledby="status-unknown">'
                f'<h2 id="status-unknown">计数不可信：{html.escape(label)}</h2>'
                "<p>读不到的源与「确实没有」在页面上必须长得不一样，所以这里不给数字。"
                "下面每一桶的条数都显示「—」。</p></section>")
    else:
        # The third label comes from the bucket table, not a second literal:
        # QA 7257200648 §四 pointed out that「角色在做」reads as "someone is
        # working on it" while ``blocked`` means stuck, so the summary line and
        # the bucket heading must say the same thing.
        busy = BUCKET_TITLES.get("blocked") or "卡人工"
        head = (f'<p class="hint">状态：{html.escape(label)}；合计 {total} 项'
                f"（等你 {_num(counts.get('user'))}／裁决 {_num(counts.get('role'))}"
                f"／{html.escape(busy)} {_num(counts.get('blocked'))}）</p>")
    parts.append(head)
    if not view.get("index_ok"):
        parts.append(warnings(["index.json 不可读：assignments 与待办都算不出来"],
                              level="index 不可读"))
    if not view.get("outbox_ok"):
        parts.append(warnings(["outbox_state.json 不可读：未完成的动作不可见"],
                              level="outbox 不可读"))
    reasons = list(view.get("unknown_reasons") or [])
    if reasons:
        parts.append(warnings(reasons, level="为什么未知"))
    if view.get("source_error"):
        parts.append(warnings([view["source_error"]], level="数据源"))
    if view.get("unlisted_categories"):
        joined = "、".join(view["unlisted_categories"])
        parts.append(warnings(
            [(f"reporter 报告了本页没有列出的分类：{joined}"
              "（这些行未计入三个桶）")], level="分类未覆盖"))
    if view.get("report_error"):
        parts.append(warnings([view["report_error"]], level="报表未生成"))
    return "".join(parts)


def _bucket(bucket: dict, *, known: bool, tz: str | None) -> str:
    """One bucket: a count a reader can trust, then the rows behind it."""
    anchor = f"bucket-{bucket['key']}"
    count = _num(bucket.get("count"))
    heading = (f'<h2 id="{anchor}">{html.escape(bucket["title"])} '
               f'<span class="chip">{count}</span></h2>')
    if not known or bucket.get("count") is None:
        heading = (f'<h2 id="{anchor}">{html.escape(bucket["title"])} '
                   f'<span class="none">{UNKNOWN}</span></h2>')
    rows = bucket.get("rows") or []
    if not known:
        note = ('<p class="empty">源不可读，这一桶的条数未知（不是 0）。'
                "下面列出的是已经读到、但计数不可信的行。</p>")
    elif not rows:
        note = '<p class="empty">无记录：这一类当前没有待处理事项。</p>'
    else:
        note = ""
    return heading + note + _rows_table(rows, caption=bucket["title"], tz=tz)


def _rows_table(rows: list[dict], *, caption: str, tz: str | None) -> str:
    if not rows:
        return ""
    shown = rows[:ROW_LIMIT]
    cells = [[_issue_cell(row), _summary_cell(row), _quote_cell(row),
              _time_cell(row, tz)] for row in shown]
    out = table(["单号", "一句话", "原文／原因", "时间"], cells,
                caption=caption, empty="无记录")
    if len(rows) > len(shown):
        out += (f'<p class="hint">只显示前 {len(shown)} 条；'
                f'另有 {len(rows) - len(shown)} 条未显示。'
                "完整列表：<code>python -m super_agent.cli reporter</code></p>")
    return out


def _issue_cell(row: dict) -> str:
    number = row.get("number")
    if number is None:
        return f'<span class="none">{UNKNOWN}</span>'
    label = f"#{int(number)}"
    url = str(row.get("url") or "")
    if not url:
        return html.escape(label)
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'


def _summary_cell(row: dict) -> str:
    reason = str(row.get("reason") or "")
    source = str(row.get("source") or "")
    if not reason:
        return html.escape(source or UNKNOWN)
    return html.escape(reason)


def _quote_cell(row: dict) -> str:
    """The first line of the comment, or the reason there is none.

    ``quote_error`` is printed rather than an empty cell: "no quote" and "the
    source could not be asked" are different facts, and the reporter records
    which one it is per row.
    """
    quote = str(row.get("quote") or "")
    if quote:
        return html.escape(quote)
    why = str(row.get("quote_error") or "引用不可用")
    return f'<span class="none">{html.escape(why)}</span>'


def _time_cell(row: dict, tz: str | None) -> str:
    expiry = dict(row.get("expiry") or {})
    stamp = str(expiry.get("at") or "")
    if not stamp:
        return '<span class="none">时间未知</span>'
    from . import timefmt

    label, state = _age(expiry)
    # The state picks the colour (#175 r2): ``expiry--fresh/stale/unknown`` were
    # defined with no markup naming them, which is a dead rule — and a stale row
    # is exactly what a reader must not have to compute from the hour count.
    return (f'{html.escape(timefmt.local(stamp, tz))}'
            f'<br><span class="expiry expiry--{state}">{html.escape(label)}</span>')


def _age(expiry: dict) -> tuple[str, str]:
    """``(label, state)``; the state is one of the three the stylesheet colours."""
    state = str(expiry.get("state") or "unknown")
    if state == "stale":
        mark = "过期"
    elif state == "fresh":
        mark = "新鲜"
    else:
        mark, state = "时间未知", "unknown"
    age = expiry.get("age_s")
    if age is None:
        return mark, state
    return f"{mark}（{float(age) / 3600.0:.1f}h）", state


def _num(value) -> str:
    return UNKNOWN if value is None else str(int(value))


def _delivery(view: dict) -> str:
    """The delivery strip: pending, today's failures, and the last one.

    A missing state file is「无记录」with the reason — never 「0 条」. The block
    turns red when ``pending`` has reached the **queue's own** pruning ceiling
    (``decide_watch.DELIVERY_PENDING_MAX``), which is the unit that number is
    in. QA 7257200648 P1: the first version compared it against
    ``DELIVERY_MAX_PER_DAY`` — one *thread's* daily budget — so the live
    deployment's healthy 31-entry queue was painted red on every visit.
    """
    if not view.get("ok"):
        reason = view.get("problem") or "投递状态读不出"
        return ('<section class="error" role="alert" aria-labelledby="delivery">'
                '<h2 id="delivery">投递告警不可信</h2>'
                f"<p>{html.escape(reason)}</p>"
                "<p>这一块不给数字：读不到的文件与「没有待投递」必须长得不一样。</p>"
                "</section>")
    if not view.get("found"):
        return ('<section class="notices" aria-labelledby="delivery">'
                '<h2 id="delivery">投递告警</h2>'
                '<p class="empty">无记录：'
                + html.escape("；".join(view.get("reasons") or ["状态文件不存在"]))
                + "</p></section>")
    pending = view.get("pending")
    head = '<h2 id="delivery">投递告警</h2>'
    parts = [head]
    dropped = view.get("breaker_dropped_today")
    rows = [
        ("pending（已发出的提醒等 PM 收据）", _num(pending)),
        ("今天的未投递计数（当日累计）", _num(view.get("undelivered_today"))),
        # #163: 「熔断丢弃」与「重试耗尽」是两个事实。缺这个数时写 UNKNOWN，
        # 不写 0——「读不到」与「没丢」必须长得不一样。
        ("熔断丢弃 N 条（今日）", _num(dropped)),
        # #165: 「本该识别却没识别」的条数（块本身在 workbench_ui_envelope）。
        (envelope_strip.label(), envelope_strip.value(view)),
        ("今天的提醒发出次数", _num(view.get("nudges_today"))),
        ("今天的升级次数", _num(view.get("escalations_today"))),
        ("其中已升级", str(int(view.get("escalated") or 0))),
        ("统计日期", html.escape(view.get("stats_date") or "无")),
        ("状态文件", html.escape(view.get("path") or "")),
    ]
    if isinstance(view.get("newest"), dict):
        rows.append(("最近一条提醒", html.escape(envelope_strip.newest_text(view["newest"]))))
    red = any(view.get(k) for k in ("pending_red", "breaker_dropped_red",
                                    "envelope_mismatch_red"))
    note = (f'<p class="notices" role="alert">pending 已达 '
            f'{int(view.get("pending_red_at") or 0)} 条（队列裁剪上限，'
            "已升级的条目只保留最近这么多）：队列接近溢出，"
            "更旧的提醒即将被裁掉而不再可见。</p>" if bool(view.get("pending_red")) else "")
    note += envelope_strip.note(view)
    if view.get("breaker_dropped_red"):
        note += ('<p class="notices" role="alert">今天有 '
                 f'{int(dropped)} 条交付提醒被熔断丢弃：它们没有发给 PM，'
                 "也不会自动补发（停发至次日 0 点）。这一项不是「重试耗尽」，"
                 "两件事分开计。</p>")
    parts.append(note)
    parts.append(kv(rows))
    if view.get("breakers"):
        parts.append(warnings(
            [f"熔断中的线程：{'、'.join(html.escape(str(x)) for x in view['breakers'])}"],
            level="熔断"))
    if view.get("baseline") is False:
        parts.append(warnings(
            ["baseline_established 不是 true：下一轮可能重建基线并重放历史"],
            level="基线"))
    log = view.get("log") or {}
    if log.get("exists"):
        detail = f'{int(log.get("lines") or 0)} 行'
        if log.get("last"):
            detail += f'；最近：{html.escape(str(log["last"]))}'
        if log.get("breaker_lines"):
            detail += f'；其中熔断留痕 {int(log["breaker_lines"])} 行（不重试）'
            if log.get("breaker_last"):
                detail += f'，最近一条：{html.escape(str(log["breaker_last"]))}'
        if log.get("problem"):
            detail = html.escape(str(log["problem"]))
        parts.append(f'<p class="hint">未投递队列（{html.escape(str(log.get("path") or ""))}）：'
                     f"{detail}</p>")
    else:
        parts.append('<p class="hint">未投递队列：无记录'
                     "（delivery_undelivered.log 不存在——不是「0 条失败」）</p>")
    body = "".join(parts)
    if red:
        return (f'<section class="error" role="alert" aria-labelledby="delivery">'
                f"{body}</section>")
    return f'<section class="notices" aria-labelledby="delivery">{body}</section>'


def _departed(view: dict) -> str:
    """B2: the user's decisions in their own block, each clickable."""
    rows = view.get("pending_decisions") or []
    head = "<h2>等你拍板（点进原文）</h2>"
    if not view["buckets_known"]:
        return (head + '<p class="empty">源不可读，无法确认有没有等你拍板的事项'
                "（不是「没有」）。</p>")
    if not rows:
        return head + '<p class="empty">无记录：当前没有等你拍板的事项。</p>'
    links = []
    for row in rows:
        label = f'#{row["number"]}' if row.get("number") is not None else UNKNOWN
        summary = html.escape(str(row.get("reason") or ""))
        url = str(row.get("url") or "")
        if url:
            links.append(f'<li><a href="{html.escape(url, quote=True)}">'
                         f"{html.escape(label)}</a> {summary}</li>")
        else:
            links.append(f"<li>{html.escape(label)} {summary}"
                         '<span class="none">（issue key 无 repo，无法给原文链接）</span></li>')
    return head + f"<ul>{''.join(links)}</ul>"


def _second_screen(view: dict, *, known: bool) -> str:
    """The folded half: per-project counts, storage, backlog reason counts.

    ``known`` is the reporter's ``index_ok``. When it is false, every number
    that comes *from the index* is printed as「—」: those readers return an empty
    skeleton for a damaged file, so ``0`` here would be a fabricated all-clear
    (the same rule the buckets follow).
    """
    def count(value) -> str:
        return _num(value) if known else f'<span class="none">{UNKNOWN}</span>'

    projects = list(view.get("projects") or [])
    storage = view.get("storage") or {}
    backlog = view.get("backlog") or {}
    rows = [[html.escape(str(row.get("name") or "")), count(row.get("issues")),
             count(row.get("active"))] for row in projects]
    body = ["<h2>第二屏（统计）</h2>"]
    if not known:
        body.append(warnings([("index.json 不可读：项目行来自别处，"
                               "登记的 issue 与在飞数都显示「—」")],
                             level="统计不可信"))
    body.append(table(["项目", "登记的 issue", "在飞 assignment"], rows,
                      caption="按项目统计", empty="没有项目行"))
    backlog_rows = [[html.escape(str(row.get("reason") or "")), count(row.get("count"))]
                    for row in (backlog.get("reasons") or [])]
    body.append(table(["未结原因", "条数"], backlog_rows,
                      caption="未结 needs_person 的原因分布", empty="没有未结事项"))
    # ``index.json`` bytes and the two log line counts are facts about files, not
    # about the index's contents: they stay real when the index is unreadable.
    # A line count of 0 exists only in the record ``store`` builds for every
    # path, so "the file is missing" and "the file is empty" would print the same
    # ``0`` — the flags say which one it is.
    files = view.get("files") or {}

    def lines(name: str) -> str:
        return _num(storage.get(_line_key(name))) if files.get(name) \
            else "无文件"

    body.append(kv([
        ("运行态目录", str(storage.get("state_dir") or UNKNOWN)),
        ("index.json 字节", _num(storage.get("index_bytes"))),
        ("events 行数", lines("events.jsonl")),
        ("outbox 行数", lines("outbox.jsonl")),
        ("非终态 assignment", count(backlog.get("nonterminal"))),
    ]))
    return "".join(body)


def _line_key(name: str) -> str:
    return {"events.jsonl": "events_lines", "outbox.jsonl": "outbox_lines"}[name]


__all__ = ["ROW_LIMIT", "UNKNOWN", "render_home"]
