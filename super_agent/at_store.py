"""The questionnaire as files: file one, read it, validate it, answer it.

Why this module exists (#181)
-----------------------------
``at_serve`` used to be the only reader and writer of
``<root>/atserve/questions/*.json``, which was right while the loopback page was
the only way in. #181 puts the same questionnaire inside the workbench, so two
servers now need the same three answers: where the files are, whether an answer
is still valid against the current requirement revision, and what "submitted"
means. Keeping that in the HTTP module would have meant importing a
``ThreadingHTTPServer`` into the workbench page — a second copy of the send rule
is exactly how one surface starts reporting a submission the other never sent.

So **the store is here and the transport is injected**: :func:`submit` takes a
``transport(sid, text)`` callable, and ``None`` means no send is wired. Neither
``at_serve`` nor the workbench decides what "sent" means; they decide only
whether to wire the real client (``--allow-send`` / ``engine.at_send``).

Three rules survive the move unchanged, because they are the feature:

* **one question is one file**, so filing needs no running service;
* **stale is refused, not answered** — :func:`stale_reason` compares the record's
  revision and hash with the current projection, and the caller answers 410;
* **the answer document is written before the send is attempted**, and a send
  that raises keeps the document and says so. The one failure this feature must
  never produce is a person believing an answer reached the AT when it did not.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

#: Where the question files live, under the state root. One directory, one kind
#: of file: a questionnaire is a file, so filing one does not need the service.
QUESTIONS_DIR = ("atserve", "questions")

#: Where an answered question's full text is written, one Markdown per question.
ANSWERS_DIR = ("atserve", "answers")


def _dir(root) -> Path:
    return Path(root).joinpath(*QUESTIONS_DIR)


def _path(root, qid: str) -> Path:
    return _dir(root) / f"{qid}.json"


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_question(*, root, thread: str, issue: int, comment_id: int,
                    sid: str, question: str, requirement: dict | None = None,
                    binding_keys: list[str] | None = None) -> str:
    """File one question and return its id. Needs no running service.

    AT-mode questions carry the exact requirement revision and every binding
    key that may resolve the current AT. Legacy questions remain readable.
    """
    qid = uuid.uuid4().hex[:12]
    record = {"id": qid, "thread": str(thread), "issue": int(issue),
              "comment_id": int(comment_id), "sid": str(sid or ""),
              "question": str(question or ""), "answer": "",
              "status": "pending", "submitted": False, "created_at": _now(),
              "binding_keys": list(binding_keys or [str(thread)])}
    if requirement:
        record.update(requirement_id=requirement.get("requirement_id"),
                      revision=requirement.get("revision"),
                      requirement_hash=requirement.get("requirement_hash"),
                      objective=str(requirement.get("objective") or ""),
                      interaction=dict(requirement.get("interaction") or {}))
    path = _path(root, qid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1,
                               sort_keys=True) + "\n", encoding="utf-8")
    return qid


def ensure_question(**kwargs) -> str:
    """Create a question once per comment and requirement hash."""
    root = kwargs["root"]
    comment_id = int(kwargs["comment_id"])
    requirement = kwargs.get("requirement") or {}
    digest = str(requirement.get("requirement_hash") or "")
    for path in _dir(root).glob("*.json"):
        record = load(root, path.stem) or {}
        if record.get("comment_id") != comment_id:
            continue
        if digest and record.get("requirement_hash") != digest:
            continue
        return str(record.get("id") or path.stem)
    return create_question(**kwargs)


#: The loopback address a question is served on. One constant: the port the
#: service binds and the port its links name must be the same one.
HOST = "127.0.0.1"


def url(port: int, qid: str) -> str:
    """The link a ``questions`` frame carries to the legacy page."""
    return f"http://{HOST}:{int(port)}/q/{qid}"


def load(root, qid: str) -> dict | None:
    try:
        data = json.loads(_path(root, qid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save(root, record: dict) -> None:
    path = _path(root, record["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1,
                              sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def answer_text(record: dict) -> str:
    """One short AT notification; the full answer stays in a local document."""
    return (f"【AT 答案】#{int(record.get('issue') or 0)} "
            f"r{int(record.get('revision') or 0)} 已回答；"
            f"全文：{record.get('answer_file') or '(答案文档未生成)'}")


def answer_document(root, record: dict) -> Path:
    path = Path(root).joinpath(*ANSWERS_DIR) / f"{record['id']}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    selected = record.get("choice_labels") or []
    lines = [
        f"# AT 问卷回答 · #{int(record.get('issue') or 0)}", "",
        f"- requirement_id：{record.get('requirement_id') or record.get('thread')}",
        f"- revision：{record.get('revision') or 0}",
        f"- requirement_hash：{record.get('requirement_hash') or '(legacy)'}",
        f"- question_id：{record.get('id')}",
        f"- answered_at：{record.get('answered_at') or ''}", "",
        "## 问题", "", str(record.get("question") or ""), "",
        "## 已选选项", "",
    ]
    lines.extend([f"- {label}" for label in selected] or ["- （未选择预置选项）"])
    lines.extend(["", "## 补充说明", "", str(record.get("answer") or "（无）"), ""])
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return path


def stale_reason(record: dict, requirement_resolver=None) -> str:
    if not record.get("requirement_id"):
        return ""
    if requirement_resolver is None:
        return "服务未接入需求版本校验"
    try:
        current = requirement_resolver(str(record.get("requirement_id")))
    except Exception as exc:  # noqa: BLE001 - fail closed and make it readable
        return f"需求版本读取失败：{type(exc).__name__}: {exc}"
    if not current:
        return "需求包不存在或不可读"
    if (current.get("revision") != record.get("revision")
            or current.get("requirement_hash") != record.get("requirement_hash")):
        return (f"问题属于 r{record.get('revision')}，当前需求已是 "
                f"r{current.get('revision')}；请使用最新链接")
    return ""


def _latest_sid(record: dict, binding_resolver=None) -> str:
    """The current AT session for this question, or the one it was filed for.

    A resolver that answers **nothing** must not erase the session the question
    was filed against: that turned a question with a perfectly good ``sid`` into
    "答案文档已保存，但没有回传：当前没有可用 AT 会话" the moment the binding map
    was missing or unreadable (#181). Rotation still wins when it has an answer —
    the newest binding is the receiver, and the old sid gets nothing.
    """
    recorded = str(record.get("sid") or "")
    if binding_resolver is None:
        return recorded
    binding = binding_resolver(record)
    if isinstance(binding, dict):
        return str(binding.get("session") or binding.get("sid") or recorded)
    return str(binding or recorded)


def submit(root, qid: str, answer: str, transport, *, choices=None,
           requirement_resolver=None, binding_resolver=None) -> tuple[str, str]:
    """Validate, write the answer document, then notify the latest AT."""
    record = load(root, qid)
    if record is None:
        return "failed", "question not found"
    stale = stale_reason(record, requirement_resolver)
    if stale:
        return "stale", stale
    if record.get("submitted"):
        return "already_submitted", "this question was already submitted"
    interaction = record.get("interaction") or {}
    options = interaction.get("options") or []
    by_id = {str(option.get("id")): option for option in options}
    selected = [str(value) for value in (choices or [])]
    if len(set(selected)) != len(selected) or any(value not in by_id for value in selected):
        return "invalid", "选项不存在或重复，请刷新后重试"
    if interaction.get("choice_mode") != "multiple" and len(selected) > 1:
        return "invalid", "本题只能选择一个选项"
    supplement = str(answer or "").strip()
    if not selected and not supplement:
        return "invalid", "请选择一个选项，或填写补充说明"
    if supplement and interaction.get("allow_custom") is False:
        return "invalid", "本题不允许自由补充，请只选择预置选项"
    record["sid"] = _latest_sid(record, binding_resolver)
    record["answer"] = supplement
    record["choices"] = selected
    record["choice_labels"] = [str(by_id[value].get("label") or value)
                               for value in selected]
    record["answered_at"] = _now()
    record["status"] = "answered"
    try:
        record["answer_file"] = str(answer_document(root, record).resolve())
        save(root, record)
    except OSError as exc:
        return "failed", f"答案文档写入失败：{type(exc).__name__}: {exc}"
    sid = str(record.get("sid") or "")
    if not sid:
        return "no_sid", "this question names no current AT session"
    if transport is None:
        return "no_transport", "no send transport is wired"
    try:
        transport(sid, answer_text(record))
    except Exception as exc:  # noqa: BLE001  the answer is kept; say so
        return "failed", f"{type(exc).__name__}: {exc}"
    record["submitted"] = True
    record["status"] = "submitted"
    record["submitted_at"] = _now()
    save(root, record)
    return "submitted", ""


__all__ = ["ANSWERS_DIR", "HOST", "QUESTIONS_DIR", "answer_document",
           "answer_text", "create_question", "ensure_question", "load", "save",
           "stale_reason", "submit", "url"]
