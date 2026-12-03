"""``POST /questions/<qid>``: the answer form's one write (#181).

Why this is its own module
--------------------------
#151's write table is the configuration's: ``/api/config/<operation>/<suffix>``,
JSON bodies, three gates, and a copyable ``curl`` contract. The questionnaire is
a *form*, not a configuration operation — a person clicks a radio button and
presses one button — so it needs its own route, and putting it in that table
would make ``/api/config/...`` mean two things.

**The gates are the same three, in the same order**, because the reason for each
did not change:

1. **Host** — the handler checks it before calling anything here.
2. **Token or session** — the gate has already authorised the request; this
   module only runs behind it.
3. **CSRF** — the answer form cannot set a custom header, so the value travels in
   the body and is compared against the HMAC of the request's own credential
   (:mod:`super_agent.workbench_ui_csrf`). A cross-site post carries neither
   cookie and therefore cannot match. This is the one place the mechanism
   differs from ``X-SAFKC-WRITE``, and it is a body value rather than a header
   because that is what a plain form can send.

The body is a form (``application/x-www-form-urlencoded``), capped before it is
read, drained on refusal — the same two rules ``workbench_ui_write.read_body``
follows, for the same measured reason (a refusal that closes mid-body reads as a
crash on Windows).

**The send happens here, and ``submit`` decides the outcome.** Stale is 410,
already-submitted 409, invalid 422, a send that failed 502 — the statuses the
standalone page already used, kept identical so a reader switching surfaces is
not shown a different story about the same question.
"""
from __future__ import annotations

from urllib.parse import parse_qs

from . import at_store
from . import workbench_ui_csrf as csrf_mod

#: The route prefix. The question id is the one path segment after it.
PREFIX = "/questions/"

#: Largest answer body accepted. An answer is prose plus a few option ids;
#: 64 KiB is generous and small enough that a mistake cannot fill memory.
MAX_BODY = 64 * 1024


class FormError(Exception):
    """A refused answer: ``(status, code, detail)`` for the handler."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def route(path: str) -> str | None:
    """``/questions/<qid>`` -> ``<qid>``; ``None`` for anything else.

    Shape check only, like :mod:`super_agent.workbench_ui_paths`: whether the
    question exists is the store's answer to give, and a path that is not one
    segment after the prefix is not a question id at all.
    """
    if not path.startswith(PREFIX):
        return None
    rest = path[len(PREFIX):]
    if not rest or "/" in rest or rest.startswith("."):
        return None
    return rest


def read_form(handler) -> dict:
    """The posted form as ``name -> [values]``.

    Kept as lists, not collapsed to one value: ``choice`` repeats when a person
    ticks several boxes, and collapsing it in the reader would silently answer a
    multi-select question with one option.
    """
    raw_len = str(handler.headers.get("Content-Length") or "").strip()
    try:
        length = int(raw_len)
    except ValueError:
        _refuse(handler, 411, "length_required", "作答表单必须带 Content-Length")
    if length < 0 or length > MAX_BODY:
        _refuse(handler, 413, "body_too_large",
                f"作答表单上限 {MAX_BODY} 字节，实际声明 {length}")
    raw = handler.rfile.read(length) if length else b""
    if len(raw) != length:
        raise FormError(400, "body_truncated",
                        f"表单声明 {length} 字节，实到 {len(raw)} 字节")
    return parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)


def _refuse(handler, status: int, code: str, detail: str) -> None:
    """Drain the declared body, then raise. Never returns."""
    from . import workbench_ui_drain as drain_mod

    drain_mod.drain_body(handler)
    raise FormError(status, code, detail)


def first(form: dict, name: str) -> str:
    """The first value of ``name``, or ``""``."""
    values = form.get(name) or []
    return str(values[0]) if values else ""


def choices(form: dict) -> list[str]:
    """The selected option ids, in the order the browser sent them."""
    return [str(value) for value in (form.get("choice") or [])]


def dispatch(handler, gate, insp: dict, qid: str, transport) -> tuple[int, str]:
    """Run one answer; return ``(status, html)``.

    ``transport`` is the send callable (``None`` when the deployment has not
    wired one). ``insp`` supplies the root the questions live under — the same
    root every page was rendered from, so a write cannot land in a deployment
    the form was not showing.
    """
    from . import workbench_ui_question_page as page_mod
    from . import workbench_ui_questions as questions_mod

    record = at_store.load(_root(insp), qid)
    if record is None:
        return 404, page_mod.notice_page(
            f"没有问卷 {qid!r}：文件不存在或读不出。", warn=True)
    form = read_form(handler)
    if not csrf_mod.matches(gate, handler, first(form, csrf_mod.FIELD)):
        raise FormError(403, "csrf",
                        "作答表单已过期：请重新打开这道题（换了浏览器或 Cookie 被清）")
    outcome, detail = at_store.submit(
        _root(insp), qid, first(form, "answer"), transport,
        choices=choices(form),
        requirement_resolver=_requirement_resolver(_root(insp)),
        binding_resolver=_binding_resolver(_root(insp)))
    view = questions_mod.one(_root(insp), qid)
    if outcome == "submitted":
        return 200, page_mod.render_one(view) if view.get("ok") else \
            page_mod.notice_page("已确认，答案已回传当前 AT。", qid=qid)
    if outcome == "stale":
        return 410, page_mod.notice_page(
            f"本问题已过期，答案未保存、未回传：{detail}", qid=qid, warn=True)
    if outcome == "invalid":
        return 422, page_mod.notice_page(detail, qid=qid, warn=True)
    if outcome == "already_submitted":
        return 409, page_mod.notice_page("本题已经提交，不重复回传。", qid=qid, warn=True)
    if outcome == "no_sid":
        return 409, page_mod.notice_page(
            "答案文档已保存，但没有回传：当前没有可用 AT 会话。", qid=qid, warn=True)
    if outcome == "no_transport":
        return 409, page_mod.notice_page(
            "答案文档已保存，但没有回传：本部署未接入发送通道。", qid=qid, warn=True)
    return 502, page_mod.notice_page(f"答案未回传：{detail}", qid=qid, warn=True)


def _root(insp: dict):
    from pathlib import Path

    return Path(insp["evidence"]["root"])


def _requirement_resolver(root):
    from . import requirements

    projection = requirements.load_projection(root)

    def resolve(requirement_id):
        return requirements.current(projection, requirement_id)
    return resolve


def _binding_resolver(root):
    """The live AT session for a record, read from **this** root's map.

    The standalone service resolves the binding through configuration, which is
    right for a service given ``--root`` and wrong here: the page serves one
    deployment, and answering "no current AT session" for a question this
    deployment just filed is the failure the launcher's own resolver was written
    to avoid (#132).
    """
    from pathlib import Path

    from . import session_map_store

    def binding(record):
        path = Path(root) / "issue_sessions.json"
        try:
            import json

            database = json.loads(session_map_store.read_text_shared(path))
        except (OSError, ValueError):
            return {}
        if not isinstance(database, dict):
            return {}
        for key in record.get("binding_keys") or [record.get("thread")]:
            entry = database.get(str(key)) or {}
            at = entry.get("at") if isinstance(entry, dict) else {}
            if isinstance(at, dict) and at.get("session"):
                return at
        return {}
    return binding


__all__ = ["MAX_BODY", "PREFIX", "FormError", "choices", "dispatch", "first",
           "read_form", "route"]
