"""Turning a ``bind`` into a session id, and refusing one that is not proven.

Why this module exists (#185)
-----------------------------
``bind`` had four rules in one function: an existing session needs the
``activated`` marker, its id must be well formed, ``--create`` runs the
dispatcher and requires the same marker back, and the directory a new session
lands in is a declared fact rather than a guess. None of them is a *step* --
they are the conditions a step must meet -- and keeping them in the shell is
what grew the shell.

The two dependencies are passed in: the allowlist reader and the session
creator. Both are already the shell's (it owns the flags that name them), and a
second import here would be a second answer about where projects come from.

What is **not** here: the order of the chain, the record, the gate verdict.
This module is asked only "give me a session id, or tell me why not".
"""
from __future__ import annotations

import sys
from pathlib import Path

from super_agent import console, session_ledger, session_root
from super_agent import pm_dispatch_ops as ops


class SessionRefused(RuntimeError):
    """No session id can be produced, or the one offered is not proven."""


def obtain(record: dict, args, *, allowlist, create) -> tuple[str, bool, str]:
    """``(sid, created_here, last_line)``; refuses an unproven session."""
    if args.session:
        if not args.activated:
            raise SessionRefused(
                "bind 一个已存在的会话必须给 --activated（你亲眼看到 warm-up 打了 "
                "`[dispatch] activated (`）。没看到就 bind，等于让一个没读章程的会话"
                "跑完整轮，事后看不出来")
        # QA 7309923077 P0-3: the same shape gate ``issue_cli bind`` applies, by
        # calling the same function. A truncated id can never be delivered to,
        # and ``session_broker.bind_role`` only does ``str(sid)`` -- so this is
        # the last place that can refuse one, and there is nothing to gain from
        # a second pattern that could disagree with the first.
        problem = session_ledger.sid_problem(args.session)
        if problem:
            raise SessionRefused(f"--session 不是完整 sid 形态；{problem}")
        return args.session, False, ""
    if not args.create:
        raise SessionRefused(
            "bind 需要 --session <sid> --activated，或 --create 让本工具建一个")
    if getattr(args, "dry_run", False):
        # QA 7337724052 P2-3: the flag says "print only, touch nothing outside",
        # and session creation was the one side effect it did not suppress --
        # ``send_frame`` honoured it, ``create_session`` never saw it. A
        # preview that leaves a live session behind is worse than no preview,
        # because the operator cannot tell what it proved. Refusing is honest:
        # there is nothing to show before the dispatcher has run.
        #
        # Checked **before** the reuse branch (#188 r3): the branch used to
        # return first, so a record holding a created session ran a rehearsal
        # that answered a different question from the one this refusal answers.
        raise SessionRefused(
            "--dry-run 不能配 --create：建会话会真的起一个进程，没有「只打印」的形态。"
            "要预览请去掉 --create，或用 --session <sid> --activated 演练其余步骤")
    # #188 P1-1: a previous run of THIS step may have created a session and then
    # failed to emit ``session.bound``. The record keeps that sid (and
    # ``session_created_here``), so creating another one would leave the first
    # running with nothing naming it. Reuse it and say so.
    held = str(record.get("session") or "")
    if held and record.get("session_created_here"):
        # #188 r3 P0-1: the id is only reusable while the session can still take
        # work. ``back`` now clears the field, but a record written before that
        # fix can name an archived session, and binding it writes a
        # ``session.bound`` nothing can deliver to. Ask the one authority that
        # answers this -- ``console.archived_state`` is what ``send`` refuses on.
        #
        # ``yes`` refuses; ``no`` and ``unknown`` do not. That split is ISS-76's
        # own: an unreachable session API is not evidence of archiving, and
        # refusing on it would make this repair stop working exactly when the
        # service is down -- the retry would then need ``--session`` by hand,
        # which is the duplicate-session hole P1-1 closed. ``unknown`` says so
        # on stderr instead of passing silently.
        state_word, why = console.archived_state(held)
        if state_word == "yes":
            raise SessionRefused(
                f"记录里的会话 {held[:16]}… 已归档，不能复用（{why}）。"
                f"先 console restore {held}，或 back --to checked 清掉这条记录再 bind --create")
        if state_word != "no":
            print(f"[警告] 无法确认会话 {held[:16]}… 是否已归档（{why}）；"
                  f"按 ISS-76 的口径放行，若投递失败请检查 console restore",
                  file=sys.stderr)
        return held, True, ""
        return held, True, ""
    try:
        made = create(session_name(record, args), session_cwd(record, args, allowlist),
                      timeout=args.timeout, spec=project_spec(record, args, allowlist),
                      profile=record["role"])
    except ops.OpFailed as exc:
        raise SessionRefused(str(exc)) from None
    record["session_key"] = made["name"]
    return made["sid"], True, made["last"]


def session_name(record: dict, args) -> str:
    return args.name or f"{record['role']}-{record['project']}-{record['issue']}"


def _workbench_root():
    """The deployment root a relative ``rules_root`` may anchor to, or ``None``.

    ``project_spec`` has to hand this to :func:`project_spec.spec_from_entry`: an
    allowlist entry using the ``workbench`` anchor cannot resolve without it, and
    the PM's four-step chain is refused before a session exists (#3). ``None``
    when no root resolves keeps the old behaviour -- the spec reader still says
    which anchor it could not resolve.
    """
    from super_agent import agent_config
    try:
        root, _source = agent_config.root()
    except agent_config.WorkbenchRootMissing:
        return None
    return root


def project_spec(record: dict, args, allowlist):
    """The :class:`~super_agent.project_spec.ProjectSpec` this session serves.

    ``record['project']`` is the allowlist key the chain was started for, so the
    spec describes **that** project even when the session is created somewhere
    else (a QA in the shared session root). ``None`` when the entry cannot be
    read: the caller then falls back to the old ``cwd`` derivation, which is the
    pre-P3-2 behaviour and is announced by ``session_cwd``'s warning.
    """
    if getattr(args, "no_spec", False):
        return None
    from super_agent import project_spec as spec_mod
    try:
        entry = allowlist().project(record["project"]) or {}
    except Exception:            # noqa: BLE001  a broken table is the old path's answer
        return None
    if not isinstance(entry, dict) or not entry:
        return None
    try:
        return spec_mod.spec_from_entry(record["project"], entry,
                                       workbench_root=_workbench_root())
    except spec_mod.ProjectSpecError as exc:
        raise SessionRefused(f"项目 {record['project']!r} 的 Spec 解析失败：{exc}") from None


def session_cwd(record: dict, args, allowlist) -> str:
    """Where the new session is created: declared facts, never a guess.

    worker -> the project's ``cwd`` from ``allowlist.json``; qa/at/pm -> the
    declared ``agent.session_root`` (``pm.md`` §3.4's three directories, which do
    not derive from one another).

    A **relative** project ``cwd`` is refused by the probe rather than resolved
    against anything: ``dispatch_cli`` calls ``os.path.abspath`` on what it is
    given, so handing it ``"."`` from an allowlist entry would put the worker in
    whichever directory the PM happened to run from -- measured as the exact
    accident the Issue's addendum records. The declaration is a fact about the
    deployment; it cannot mean "wherever the caller stands".
    """
    if args.cwd:
        return str(Path(args.cwd).expanduser())
    if record["role"] == "worker":
        # P3-2: the worker runs **in the project**, so the project's cwd is the
        # answer here as well as in the spec. One call, so the two cannot
        # disagree about which directory that is.
        spec = project_spec(record, args, allowlist)
        if spec is not None:
            return str(spec.cwd)
        from super_agent import pm_dispatch_probe as probe
        try:
            return probe.worker_cwd(allowlist(), record["project"])
        except LookupError as exc:
            raise SessionRefused(str(exc)) from None
    try:
        return session_root.session_root()
    except session_root.SessionRootMissing as exc:
        raise SessionRefused(str(exc)) from None
