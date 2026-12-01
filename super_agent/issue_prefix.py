"""The first line of a comment: who wrote it, what it did, who to tell.

Why this module exists (#166)
-----------------------------
These three functions decide one thing -- the bracketed head of a comment -- and
they do it with no network, no file and no deployment state: a role, a session
key, an action word in, a string out. They lived inside :mod:`super_agent.issue_cli`
because that is their only caller, and that is exactly the argument that keeps a
CLI growing: ``issue_cli`` is over the size target and everything that "belongs
to it" was being charged to it.

:class:`Denied` moved with them. It is raised by these checks and by nothing
else in the CLI's policy layer, and keeping the exception next to the rules that
raise it means a caller can read one file to learn what a refusal can say.
``issue_cli`` re-exports it under the same name, so ``except issue_cli.Denied``
and ``issue_cli._prefix`` keep working -- a split that breaks its callers is a
rename, not a refactor.

Two shapes, and the reason for each
-----------------------------------
* **five-part** ``[who]-[do]-[notify]-[project]-[cid]`` (ISS-99) -- the caller
  named an action. The action is checked against the whitelist here: a typo that
  reached GitHub would read as "no notification" to the engine, and the writer
  would never learn why nobody answered.
* **legacy** ``[WK:<name>]`` / ``[QA]`` -- unchanged, because thousands of
  comments already on GitHub carry that shape.

The first segment is a **session key**, never a bare role marker. ``[SC]``
carries no name, so the engine cannot attribute the comment and
``parse_delivery`` refuses it: the comment looks correct and is silently not a
delivery. That hole is why the five-part branch has no prefix fallback.
"""
from __future__ import annotations

import re
import sys

from . import markers
from . import role_config as roles_mod


class Denied(Exception):
    """The call is not allowed. Maps to exit code 3, never a request."""


def delivery_name(name: str, table: roles_mod.RoleConfig) -> str:
    """Validate ``--worker-name``; the name goes straight into an engine regex.

    The engine matches a delivery to an assignment by exact string equality
    (``assignments.py`` compares ``session_key`` with the name in ``[WK:<name>]``),
    so one missing prefix is ``assignment.unmatched``: the delivery is not
    recorded, the QA pass is ``review.unmatched``, and nobody is reminded.
    A name that carries no role prefix at all gets a warning for that reason.
    """
    text = (name or "").strip()
    if not text or len(text) > 64 or "]" in text:
        raise Denied(
            f"--worker-name 必须是 1..64 个不含 ']' 的字符"
            f"（引擎正则是 '{{1,64}}'）：{name!r}")
    low = text.lower()
    if not any(low.startswith(p) for p in table.session_prefixes()):
        print(f"  ⚠ --worker-name={text!r} 看起来少了角色前缀。"
              f"引擎用精确相等把交付挂到 assignment，少前缀即 assignment.unmatched。",
              file=sys.stderr)
        print("  ⚠ 正确写法是完整会话键名，例如 wk-ISS-92-dev-20261118。",
              file=sys.stderr)
    return text


def already_prefixed(body: str, prefix: str) -> bool:
    """Is the body's first line already carrying ``prefix``?

    Two shapes need care. A bare ``[SC]`` is not a delivery marker at all, so a
    body starting with ``[SC] 请求裁决`` must still get its name. And a verdict
    prefix is a subset of a dispatch prefix: ``[PM:TASK]`` already is a ``[PM]``
    line, so adding one more produces ``[PM] [PM:TASK] ...`` and the task book
    is then read as a verdict.
    """
    first = (body or "").lstrip()
    if prefix.lower() == "[pm]":
        return bool(re.match(r"\[PM(?::TASK)?\]", first, re.IGNORECASE))
    if ":" in prefix:
        bare = prefix.split(":", 1)[0].rstrip("]")
        return bool(re.match(re.escape(bare) + r"[:]", first, re.IGNORECASE))
    bare = prefix.rstrip("]")
    return bool(re.match(re.escape(bare) + r"[:\]]", first, re.IGNORECASE))


def prefix(role: str, worker_name: str | None, table: roles_mod.RoleConfig,
           *, do: str = "", notify: str = "", project: str = "",
           cid: str = "", session_key: str = "") -> str:
    """The first-line prefix for this comment; see the module docstring."""
    if do:
        action = do.strip()
        if action not in markers.NOTIFY_ACTIONS:
            raise Denied(
                f"--do {action!r} 不在白名单（{len(markers.NOTIFY_ACTIONS)} 个）："
                f"{'、'.join(markers.NOTIFY_ACTIONS)}")
        # Order: --worker-name (delivery roles) -> --session-key (every role) ->
        # refuse. The last step is a refusal, not a fallback to the prefix:
        # a fallback produces the broken shape silently.
        who = (worker_name or session_key or "").strip().strip("[]")
        if not who:
            raise Denied(
                "五段式首段必须是会话键名：给 --worker-name（交付角色）或 --session-key。"
                f"裸角色标记 {table.prefix(role)!r} 不算键名——引擎无法归属，"
                "parse_delivery 会判它不是交付。")
        if not notify:
            raise Denied("--do 必须配 --notify（不通知写 'No Notify'）")
        if not project:
            raise Denied("--do 必须配 --project-key（gh_projects.json 的键）")
        head = f"[{who}]-[{action}]-[{notify}]-[{project}]"
        if cid:
            head += f"-[{cid}]"
        return head
    if worker_name is not None:
        delivery = table.delivery_prefix(role)
        if not delivery:
            raise Denied(
                f"角色 {role!r} 不能用 --worker-name 拼交付前缀"
                f"（可拼：{'/'.join(sorted(table.delivery))}）。"
                f"{role!r} 不产交付：用 {table.brackets(role)} ＋ verdict 标记")
        return f"[{delivery}:{delivery_name(worker_name, table)}]"
    if role == "worker":
        raise Denied("worker 角色必须给 --worker-name（拼成 [WK:<任务名>]）")
    return f"[{table.prefix(role)}]"
