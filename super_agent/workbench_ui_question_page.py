"""The questionnaire pages inside the workbench: list, one question, its answer.

Why this module exists (#181)
-----------------------------
The reader who has a question pending should not have to follow a bare URL from
an Issue comment: #157 moved the questionnaire into the workbench, and this is
the markup half. Two pages, one subject each:

* ``/questions`` — every project's questions in one table, pending ones first;
* ``/questions/<qid>`` — the question, its options, and the form that answers it.

**No ``<script>``, and the answer form is a plain form.** The workbench's own rule
(``tests/test_workbench_ui.py``) is that a local page renders with the network
down, and #151's confirm step is a copyable command for the same reason. A
questionnaire cannot ask a person to type a ``curl`` line to answer a radio
button, so the form posts normally and carries the ``csrf`` value checked by
:mod:`super_agent.workbench_ui_questions_write`.

Three states, three sentences, and never one for another:

* **pending** — the form;
* **stale** — no form, and the page says why: the record's revision is not the
  current one, and an answer to a superseded question is not saved or sent;
* **submitted** — the answer summary and the moment it was sent, read from the
  record rather than re-rendered from the form.

Every value is escaped at the point it is inserted, like the other page modules.
"""
from __future__ import annotations

import html

from . import workbench_ui_query as query_mod
from .workbench_ui_page import page, table, warnings
from .workbench_ui_questions import PENDING, STALE, STATE_WORDS
from .workbench_ui_shell import UNKNOWN, refusal

#: The route a question's page lives on, spelled once.
PAGE_PATH = "/questions"


def list_view(insp: dict, query: str = "") -> dict:
    """Every question in the deployment, with the tally the badge counts.

    ``?state=`` narrows the table — the same page, one filter, so a reader who
    wants only 「待答」 does not need a second route.
    """
    from . import workbench_ui_questions as questions_mod

    if not insp.get("ok"):
        return {"ok": False, "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    found = questions_mod.rows(insp["evidence"]["root"])
    wanted = query_mod.value(query, "state")
    tally = {state: len([row for row in found["rows"] if row["state"] == state])
             for state in STATE_WORDS}
    return {"ok": True, "warnings": [], "rows":
            [row for row in found["rows"] if not wanted or row["state"] == wanted],
            "state": wanted, "tally": tally, "path": found["path"],
            "exists": found["exists"], "unreadable": found["unreadable"]}


def one_view(insp: dict, qid: str, *, csrf: str = "") -> dict:
    """One question, plus the value its form must echo when it is answerable."""
    from . import workbench_ui_questions as questions_mod

    if not insp.get("ok"):
        return {"ok": False, "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    view = questions_mod.one(insp["evidence"]["root"], qid)
    if view.get("ok") and view["state"] == PENDING:
        view["csrf"] = csrf
    return view


# ------------------------------------------------------------------- list page
def render_list(view: dict) -> str:
    """All projects' questions: a tally, then one table."""
    title = "AT 问卷"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="questions")
    body = [warnings(view.get("warnings") or [])]
    tally = view["tally"]
    body.append('<p class="hint">'
                + " · ".join(f'{STATE_WORDS[state]} <span class="chip">'
                             f'{tally[state]}</span>' for state in STATE_WORDS)
                + f'　来源 {html.escape(view["path"])}</p>')
    if not view["exists"]:
        body.append('<p class="empty">还没有任何问卷：这个部署还没问过问题。</p>')
        return page(title, "".join(body), here="questions")
    if view["unreadable"]:
        body.append(warnings(
            [(f"{view['unreadable']} 份问卷文件读不出（计数里不含它们）。"
              "这不是「没有问卷」：去 <code>atserve/questions/</code> 看具体文件。")],
            level="读不出"))
    body.append(table(["单", "项目", "revision", "状态", "问题", "提交时刻"],
                      [_list_cells(row) for row in view["rows"]],
                      caption="问卷清单", empty="没有符合条件的问卷"))
    body.append(_state_links(view["state"]))
    body.append('<p class="hint">链接指向本工作台的问卷页；旧 58731 的 '
                "<code>/q/&lt;id&gt;</code> 在工作台发布地址后会 301 到这里。</p>")
    return page(title, "".join(body), here="questions")


def _list_cells(row: dict) -> list[str]:
    href = html.escape(f"{PAGE_PATH}/{row['id']}")
    issue = (f"#{int(row['issue'])}" if row.get("issue") is not None
             else html.escape(row["thread"]) or UNKNOWN)
    return [f'<a href="{href}">{html.escape(issue)}</a>',
            html.escape(repo_label(row["thread"])),
            html.escape(f"r{row['revision']}") if row["revision"] else UNKNOWN,
            _state_cell(row), html.escape(row["question"]) or UNKNOWN,
            html.escape(row["submitted_at"]) or UNKNOWN]


def _state_cell(row: dict) -> str:
    """The state word, and for a stale row the reason it cannot be answered."""
    word = STATE_WORDS.get(row["state"], row["state"])
    if row["state"] == STALE and row.get("reason"):
        return (f'<span class="none">{html.escape(word)}</span>'
                f'<br><span class="hint">{html.escape(row["reason"])}</span>')
    return html.escape(word)


def _state_links(current: str) -> str:
    """The one filter: every state, plus 「全部」."""
    items = ['<li><a href="/questions">全部</a></li>']
    for state, word in STATE_WORDS.items():
        mark = ' aria-current="page"' if state == current else ""
        items.append(f'<li><a href="/questions?state={state}"{mark}>'
                     f"{html.escape(word)}</a></li>")
    return '<nav aria-label="按状态筛选"><ul>' + "".join(items) + "</ul></nav>"


def repo_label(thread: str) -> str:
    """The project half of a thread, or the fact that it names none."""
    from .workbench_ui_questions import repo_of

    return repo_of(thread) or "（无法归属）"


# -------------------------------------------------------------------- one page
def render_one(view: dict) -> str:
    """One question: the prompt, then the form or the reason there is none."""
    title = "AT 问卷"
    if not view.get("ok"):
        return page(title, refusal(title, list(view.get("errors") or [])),
                    here="questions")
    body = [warnings(view.get("warnings") or []), _question_block(view)]
    if view["state"] == PENDING:
        body.append(_form(view))
    elif view["state"] == STALE:
        body.append(_stale_block(view))
    else:
        body.append(_answered_block(view))
    body.append('<p class="hint"><a href="/questions">← 回到问卷清单</a></p>')
    return page(title, "".join(body), here="questions",
                project=repo_label(view["thread"]))


def _question_block(view: dict) -> str:
    """The prompt and the four coordinates a reader needs to trust it."""
    thread = str(view["thread"])
    meta = [html.escape(thread or "（问卷没有所属单）")]
    if view["requirement_id"]:
        meta.append(html.escape(view["requirement_id"]))
    meta.append(html.escape(f"revision {view['revision']}"))
    parts = ['<section class="block" aria-labelledby="question-heading">',
             '<p class="eyebrow">本轮一个问题</p>',
             '<h2 id="question-heading">'
             + (html.escape(view["question"]) or UNKNOWN) + "</h2>",
             f'<p class="hint">{" · ".join(meta)}</p>']
    if view["objective"]:
        parts.append(f'<p class="hint">目标：{html.escape(view["objective"])}</p>')
    parts.append("</section>")
    return "".join(parts)


def _form(view: dict) -> str:
    """The answer form: options, the补充 box, and the value the route checks."""
    interaction = view["interaction"]
    rows = []
    multiple = interaction["choice_mode"] == "multiple"
    input_type = "checkbox" if multiple else "radio"
    for index, option in enumerate(interaction["options"]):
        rows.append(_option(option, index, input_type))
    body = []
    if rows:
        legend = "选择一个或多个选项" if multiple else "选择一个选项"
        body.append(f"<fieldset><legend>{legend}</legend>"
                    '<p class="hint">可只补充说明；选项与补充会一起保存。</p>'
                    f'<div class="options">{"".join(rows)}</div></fieldset>')
    if interaction["allow_custom"]:
        body.append(_supplement(bool(rows)))
    body.append(f'<input type="hidden" name="csrf" '
                f'value="{html.escape(view.get("csrf") or "")}">')
    body.append('<div class="submit-row"><p class="hint">确认后保存全文，'
                "并通知当前 AT。重复提交不会重复发送。</p>"
                '<button type="submit">确认并回答 AT</button></div>')
    action = html.escape(f"{PAGE_PATH}/{view['id']}")
    return (f'<form method="post" action="{action}" '
            'aria-labelledby="question-heading" class="token">'
            + "".join(body) + "</form>")


def _option(option: dict, index: int, input_type: str) -> str:
    """One selectable option. The description is linked, not merely adjacent."""
    option_id = str(option.get("id") or "")
    control_id = f"choice-{index}"
    description = str(option.get("description") or "")
    describedby = f' aria-describedby="{control_id}-description"' if description else ""
    note = (f'<span id="{control_id}-description" class="hint">'
            f"{html.escape(description)}</span>" if description else "")
    return (f'<div class="option"><input type="{input_type}" id="{control_id}" '
            f'name="choice" value="{html.escape(option_id)}"{describedby}>'
            f'<label for="{control_id}">'
            f'{html.escape(str(option.get("label") or option_id))}</label>'
            f"{note}</div>")


def _supplement(has_options: bool) -> str:
    """The free-text box; required only when there is nothing else to answer."""
    label = "补充说明" if has_options else "你的回答"
    required = "" if has_options else " required"
    return ('<div class="supplement"><label for="answer">'
            f"{html.escape(label)}</label>"
            '<p id="answer-hint" class="hint">填写约束、偏好或其他选项没有覆盖'
            f'的内容。</p><textarea id="answer" name="answer" rows="5"{required} '
            'aria-describedby="answer-hint"></textarea></div>')


def _stale_block(view: dict) -> str:
    """No form: a superseded question is not answered, and the page says why."""
    reason = html.escape(view.get("reason") or "本问题已过期")
    return ('<section class="error" role="alert" aria-labelledby="stale-heading">'
            '<h2 id="stale-heading">本问题已过期，未提交</h2>'
            f"<p>{reason}</p>"
            '<p class="hint">请用最新 revision 的链接；这一份的答案不会被保存，'
            "也不会回传。</p></section>")


def _answered_block(view: dict) -> str:
    """The answer as recorded, and when it was sent."""
    parts = ["<h2>已提交</h2>"]
    labels = view.get("choice_labels") or []
    if labels:
        parts.append("<p><strong>已选：</strong>"
                     + html.escape("；".join(labels)) + "</p>")
    if view.get("answer"):
        parts.append('<pre class="answer">' + html.escape(view["answer"]) + "</pre>")
    if not labels and not view.get("answer"):
        parts.append('<p class="empty">这份问卷没有记录到答案内容。</p>')
    sent = str(view.get("submitted_at") or "")
    parts.append(f'<p class="hint">回传时刻：{html.escape(sent) or UNKNOWN}'
                 "（答案只回当前 AT 会话）</p>")
    if not sent:
        parts.append(warnings(["记录写着已答，但没有回传时刻：可能只保存、未送出。"],
                              level="回传"))
    return "".join(parts)


def notice_page(message: str, *, qid: str = "", warn: bool = False) -> str:
    """The answer's outcome when the question can no longer be rendered."""
    body = warnings([message], level="未回传" if warn else "已回传")
    tail = (f'<p class="hint"><a href="{html.escape(PAGE_PATH + "/" + qid)}">'
            "回到这道题</a></p>" if qid else "")
    return page("AT 问卷", body + tail, here="questions")


__all__ = ["PAGE_PATH", "list_view", "notice_page", "one_view", "render_list",
           "render_one", "repo_label"]
