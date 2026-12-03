"""The write forms: one section per operation, one restart badge per field (#151).

Why this module exists
----------------------
Split out of :mod:`super_agent.workbench_ui_config_page` by #179, which added a
third subject to that file (the rule layers) and pushed it past the 300-logic-line
target. This is the section the page was already documenting as its own: every
form is the same five lines with a different label, and the one thing that must
not drift — the restart badge (裁定 B, 判据 9) — is printed from the plan here
rather than typed beside each label.

The copyable confirm command is the contract, not decoration: it shows the
method, the CSRF header and the ``confirm: true`` body in one line, because a
plain button cannot set that header and would fail with 403 while reading as a
bug.

Nothing here writes and nothing here decides an operation.
"""
from __future__ import annotations

import html

#: Ruling B's three classes as the words the page prints. The value comes from
#: the plan (:func:`super_agent.workbench_config_plan.plan`); this table only
#: names it, so a new class is refused by :func:`marker` rather than rendered as
#: an empty badge.
RESTART_WORDS = {
    "immediate": "立即生效（引擎每轮读这张表）",
    "restart": "改后需重启引擎",
    "next_dispatch": "下次派单起生效",
}


def marker(restart: str) -> str:
    """The 「需重启／立即生效」 badge for one operation (裁定 B, 判据 9).

    Every writable field carries one: the page used to leave ``restart`` in the
    JSON and print nothing beside the input, so 裁定 B's 「每个可写字段旁必须有
    标记」 was only true for a caller reading the API (QA P1-1). An unknown class
    is printed verbatim rather than dropped — a badge that vanishes is the failure
    this check exists for.
    """
    text = RESTART_WORDS.get(restart, restart or "未标注（缺陷）")
    cls = "state--ok" if restart == "immediate" else "state--warn"
    return f'<span class="state {cls}">{html.escape(text)}</span>'


def field(ident: str, name: str, label: str, restart: str,
          options=()) -> str:
    """One labelled control: a ``<select>`` when ``options`` are known, else text.

    The dropdown is not a convenience (#180 判据 3): a model typed by hand is a
    model the dispatcher refuses at the next dispatch, and the refusal arrives as
    a dead turn rather than as "this word is not a model". ``options`` empty means
    the catalog could not be read — the page says why in its own section and the
    field degrades to free text rather than to an empty list that reads as "you
    have no models" (#148).
    """
    input_id = f"{html.escape(ident)}-{html.escape(name)}"
    head = (f'<label for="{input_id}">{html.escape(label)} {marker(restart)}</label>')
    if not options:
        return (f'{head}<input id="{input_id}" '
                f'name="{html.escape(name)}" autocomplete="off">')
    cells = "".join(f'<option value="{html.escape(str(option))}">'
                    f'{html.escape(str(option))}</option>' for option in options)
    return (f'{head}<select id="{input_id}" name="{html.escape(name)}">'
            f'<option value="">（不改）</option>{cells}</select>')


def form(operation: str, title: str, tag: str, fields: dict, csrf: str,
         restart: str = "", choosable=None) -> str:
    """One operation's section: labelled inputs, one badge each, the confirm line.

    ``choosable`` maps a field name to its options; a name absent from it renders
    a text input, which is how the rule-path fields and every zone name stay plain
    while ``model``/``effort``/``role`` become selections.
    """
    ident = f"{operation}-{tag}"
    choosable = choosable or {}
    inputs = [field(ident, name, label, restart, choosable.get(name, ()))
              for name, label in fields.items()]
    command = (f"curl -X POST 'http://127.0.0.1:58733/api/config/"
               f"{operation}/preview.json?t=&lt;token&gt;' "
               f"-H 'Content-Type: application/json' -H '{csrf}: 1' "
               f"-d '{{...}}'")
    return (f'<section class="block" aria-labelledby="{html.escape(ident)}">'
            f'<h3 id="{html.escape(ident)}">{html.escape(title)}'
            f'<span class="tag">{html.escape(tag)}</span></h3>'
            '<div class="grid">' + "".join(inputs) + "</div>"
            f'<p class="hint">preview：<code>{command}</code></p>'
            f'<p class="hint">确认时把 URL 里的 <code>preview</code> 换成 '
            f'<code>apply</code>，并在请求体加 <code>"confirm": true</code>。</p>'
            "</section>")


def render(data: dict) -> str:
    """Every writable operation's section, then every import's.

    The command shown is the **contract** (see the module docstring), which is
    why imports get a form too: their body comes from a file, but the call that
    previews it is the same call.
    """
    body = ["<h2>写操作（#151）</h2>"]
    body.append('<p class="hint">每个操作先 <code>preview</code> 看 diff；'
                '确认后带 <code>"confirm": true</code> 调 <code>apply</code>。</p>')
    choosable = data.get("choosable") or {}
    for operation, (title, tag, fields) in data["writable"].items():
        body.append(form(operation, title, tag, fields, data["csrf"],
                         data["restart"].get(operation, ""),
                         choosable.get(operation) or {}))
    for operation, (title, tag, hint) in data["imports"].items():
        body.append(form(operation, title, tag,
                         {"file": hint, "repo": "项目 owner/repo（台账必填）"},
                         data["csrf"], data["restart"].get(operation, "")))
    return "".join(body)


__all__ = ["RESTART_WORDS", "field", "form", "marker", "render"]
