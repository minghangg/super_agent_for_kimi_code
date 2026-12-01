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

import os
import re
import sys

from . import agent_config, markers
from . import role_config as roles_mod

#: Variable that may name the project table. Same name the CLI reads.
PROJECTS_ENV = "SAFKC_PROJECTS_FILE"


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


def five_part_pushed_down(body: str, *, do: str = "") -> str:
    """The warning a legacy prefix earns when the body is already a title, else ``""``.

    #174 边界 2. ``prefix()`` has no ``--do`` branch to take when the caller did
    not pass one, so it returns the bare role marker and the body becomes
    ``[SC] [scout-…]-[交接完成]-…``. ``parse_delivery`` then matches ``[SC:name]``
    or ``[SC]`` - never the five-part title hiding one character later - so the
    comment looks correct and is read as discussion. ``issue_prefix``'s own
    module docstring calls that hole out; the fix here is to say so at write
    time instead of leaving the writer to discover it from silence.

    Not a refusal: a WARN only. Plenty of comments legitimately open with a
    title they are *discussing*, and turning that into an error would create a
    new way for a legitimate comment to fail.
    """
    if str(do or "").strip():
        return ""
    five = markers.parse_five(str(body or ""))
    if five is None:
        return ""
    return (f"  ⚠ 正文首行已是五段式（[{five['do']}]），会被裸前缀压住，"
            f"引擎读不到——改用 --do {five['do']} --notify {five['notify']} "
            f"--project-key <项目键> 生成首行。")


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


def missing_projects_message(path, default_projects) -> str:
    """The refusal for an absent project table, listing **every** place it is read.

    (#166) The old message named the file it tried and three ways to supply one,
    but not the paths the other three resolve to -- so a reader who set
    ``$SAFKC_PROJECTS_FILE`` in one shell and was now in another could not see
    which file the variable *would* have named. The candidates are produced by
    the same functions the loader calls, so they cannot drift from its order.

    Lives here rather than in the CLI for the reason ``worker.md`` §3.1 gives: a
    new pure function does not go into a file that is already over the target.
    """
    candidates = [
        f"--projects-file <路径>（本次尝试：{path}）",
        f"${PROJECTS_ENV}（当前：{os.environ.get(PROJECTS_ENV) or '未设置'}）",
        (f"{agent_config.config_path()} 的 github.projects_file"
         f"（当前：{agent_config.projects_file() or '未配置'}）"),
        f"{agent_config.config_path()} 的 github.projects 内联表（当前：空）",
    ]
    listed = "\n  ".join(f"{i}) {c}" for i, c in enumerate(candidates, 1))
    return ("项目表未配置。按这个顺序找，全空才拒：\n  "
            + listed
            + f"\n末位默认值是 {default_projects}。")


def previous_binding(key: str, bind_role: str, threads: dict | None,
                     error: str = "") -> str:
    """One line saying what this position held before, or that it held nothing.

    Three answers, and they are not interchangeable (#166): the thread is absent
    (never bound), the thread is ``null`` (a writer left a null entry), and the
    role held a session (it is being overwritten). Without this a rebind silently
    replaces the record the scheduler reads, and nobody can tell a first bind
    from the fourth.

    ``threads`` is passed in, not read here: the CLI owns the reading and its
    ``cfg``. ``error`` carries a read failure so the caller can report it without
    this function swallowing the exception.
    """
    if error:
        return f"  上一绑定：读不出（{error}）"
    if threads is None or key not in threads:
        return "  上一绑定：无（该单从未绑定，本次首次）"
    entry = threads.get(key)
    if entry is None:
        return "  上一绑定：无（该单在 issue_sessions.json 里是 null，本次首次）"
    if not isinstance(entry, dict):
        return f"  上一绑定：无（该单记录类型异常：{type(entry).__name__}）"
    record = entry.get(bind_role)
    if not isinstance(record, dict):
        return f"  上一绑定：{bind_role} 无（该单绑定过其他角色）"
    return (f"  上一绑定：{bind_role} = {str(record.get('session') or '')[:16]}…"
            f"（{record.get('bound') or '时间未记'}；本次覆盖）")
