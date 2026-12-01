"""PM dispatch in four steps, each one printable, each one reversible.

Why this exists (#166)
----------------------
A PM dispatch is four mechanical actions with side effects of increasing cost:
pick the project and the role, look at the session and its ctx, bind, send. Each
one already had a tool. What was missing was the **chain**: nobody could see
which actions had already happened, so a retry after a failure could rebind a
different session over a live one, or dispatch into a session that had never
been bound.

    choose (start) -> check -> bind -> dispatch -> done

Every step is its own command and writes a record (see
:mod:`super_agent.pm_dispatch_state`), so a failure leaves an inspectable state
instead of a half-done sequence in somebody's scrollback.

What this tool is not
---------------------
It is a **串行器, not a reimplementation**. The decisions stay where they live:

* project list and per-project cwd -- ``allowlist.json`` (the only source; a
  project that is not in it would be refused at dispatch anyway, so listing it
  here would promise something the gate will not allow);
* ctx thresholds and the verdict -- :mod:`super_agent.ctx_gate`, which already
  reads ``agent.json``'s ``ctx_gate.thresholds.*`` (#173). Nothing here hardcodes
  the one-shot or handoff line: those numbers are deployment data, and a second
  copy is a second answer;
* "did it come up" -- the dispatcher's own ``activated (`` line;
* session creation -- ``dispatch_cli``.

Deliberate refusals
-------------------
* ``bind`` before the warm-up printed ``activated (`` is refused: a session that
  has not read its charter will run a whole turn on defaults, and the failure is
  invisible afterwards (``pm.md`` §3.4, hard constraint 5).
* ``dispatch`` never edits the issue body: ``issue_cli edit`` belongs to the
  supervisor, and a PM that rewrites the requirement is the "second source of
  truth" the contract forbids. The refusal names the supervisor.
* ``back`` archives, never deletes (hard constraint 6): an archive can be
  restored and its ledger row is what "reuse or create" reads next time.

Run ``python tools/pm_dispatch.py --help`` for the four steps.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from super_agent import (
    agent_config,
    pm_dispatch_cli,
    session_ledger,
    session_root,
)
from super_agent import pm_dispatch_ops as ops
from super_agent import pm_dispatch_probe as probe
from super_agent import pm_dispatch_state as state

#: Roles this tool may bind, from the module that also offers them as flags.
#: A second tuple here would let the parser offer one the step refuses.
BINDABLE = pm_dispatch_cli.BINDABLE

EXIT_OK = 0
EXIT_REFUSED = 3
EXIT_BAD_STATE = 4


class Refused(RuntimeError):
    """The step cannot run. Printed with the reason and a non-zero code."""


# ---------------------------------------------------------------- environment
def _cfg() -> dict:
    from super_agent import config as config_mod
    return config_mod.load(overrides=agent_config.overrides())


def _allowlist(path: str | None = None):
    try:
        return probe.load_allowlist(path, checkout=ROOT)
    except LookupError as exc:
        raise Refused(str(exc)) from None


def _runtime_root() -> Path:
    from super_agent import config_paths
    root, _note = config_paths.runtime_root(_cfg())
    return root


def cmd_start(args) -> int:
    """Step 1: choose project, issue and role; show what is already recorded.

    The project list is ``allowlist.json``'s, and the count of projects known
    only to the GitHub project table is reported so the gap is visible rather
    than surprising (hard constraint 2: no project name in code).
    """
    table = _allowlist(args.allowlist)
    projects = probe.project_names(table)
    if args.list:
        for line in probe.list_rows(table):
            print(line)
        extra, problem = probe.github_only_projects(projects)
        if problem:
            print(f"\n[警告] {problem}", file=sys.stderr)
        if extra:
            print(f"\n另有 {len(extra)} 个在 GitHub 项目表里、但不在 allowlist"
                  f"（派了也会被 allowlist 拒）：{', '.join(extra)}", file=sys.stderr)
        return EXIT_OK
    if not args.project or not args.issue:
        raise Refused("start 需要 --project 与 --issue（先 --list 看可选项目）")
    if args.project not in projects:
        raise Refused(f"未知项目 {args.project!r}（allowlist 里可选：{'/'.join(projects)}）")
    if args.role not in BINDABLE:
        raise Refused(f"--role 只能是 {'/'.join(BINDABLE)}")
    record, path, created = state.open_or_create(
        _runtime_root(), args.project, args.issue, args.role)
    if created:
        print(f"新建记录：{record['step']} → {path}")
    else:
        print(f"已有记录：{record['step']}（{record['updated_at']}）"
              f"，session={record.get('session') or '无'}")
        print("  继续下一步，或用 back 回退；要重来请 back 到 created")
    entry = probe.entry_of(table, args.project)
    # Same call ``--list`` uses (SR r3): what this prints is what ``bind --create``
    # will pass to the dispatcher, or the refusal that stops it.
    print(f"项目 {args.project}：repo={entry.get('repo')}"
          f"  cwd={probe.cwd_note(table, args.project)}")
    print(f"角色 {args.role}；单号 #{int(args.issue)}")
    return EXIT_OK


def cmd_check(args) -> int:
    """Step 2: what this issue already has bound, and what the gate says.

    Four outcomes, and they are different answers, not one answer with a tone:
    ``reuse`` (a live one-shot under the ctx line), ``create`` (nothing usable),
    ``refuse`` (something is there but the gate will not let it take more work),
    ``blocked`` (the gate itself could not answer -- never read as "fine").
    """
    record, path = _load_record(args)
    thread = _thread_key(record, _allowlist(args.allowlist))
    bound = probe.bound_sessions(thread)
    sid, _name = bound.get(record["role"], ("", ""))
    gate, gate_error = probe.ask_gate(sid) if sid else ({}, "")
    decided = probe.verdict(record["role"], bound, gate, gate_error)
    record["gate"] = decided["gate"]
    record["notes"].append(f"check verdict={decided['verdict']}: {decided['reason']}")
    # Re-checking a checked record is legal (QA 7309923077 另记): refusing it
    # left `blocked`/`refuse` with no way to re-run the gate, so the only way
    # forward was a `back` that also dropped the record a step. Everything the
    # gate answers is re-derived here, so a second `check` overwrites rather
    # than advances.
    if record["step"] == "created":
        state.advance(record, "checked")
    state.save(path, record)
    lines = [f"{record['step']} → checked  单 {thread}"]
    lines.append(f"  已绑定 {record['role']} = {sid[:16]}…" if sid else "  未绑定")
    lines.append(f"结论：{decided['verdict']} —— {decided['reason']}")
    print("\n".join(lines))
    return EXIT_OK


def cmd_bind(args) -> int:
    """Step 3: bind one session, after proving it came up.

    Three refusals protect the ordering (``pm.md`` §3.4, hard constraints 5/6):

    * ``check`` said ``blocked`` or ``refuse`` -- the position is occupied and
      the gate did not clear it, so this step refuses instead of overwriting a
      live binding (QA 7309923077 P0-2: the verdict used to live only in the
      printed line, and ``bind`` never read it);
    * ``--session`` must already be up. A session given here is accepted only
      with ``--activated`` (the operator read the ``activated (`` line) or when
      this tool created it in the same run and saw the line itself;
    * ``--create`` runs :func:`create_session` and requires the ``activated (``
      marker in its output. Exit code 0 alone proves nothing.
    """
    record, path = _load_record(args)
    if record["step"] != "checked":
        raise state.StateError(f"bind 之前必须是 checked，当前 {record['step']}")
    blocker = probe.binding_blocker(record, creating=bool(args.create))
    if blocker:
        raise Refused(blocker)
    thread = _thread_key(record, _allowlist(args.allowlist))
    sid, created_here, output = _obtain_session(record, args)
    previous = _previous_binding(thread, record["role"])
    session_ledger.bind_session(thread, record["role"], sid,
                                name=record.get("session_key") or "",
                                cfg=_cfg())
    record.update(session=sid, session_created_here=created_here)
    state.advance(record, "bound")
    state.save(path, record)
    print(f"bound {thread} {record['role']} = {sid[:16]}…")
    print(f"  {previous}")
    if output:
        print(f"  建会话输出末行：{output}")
    return EXIT_OK


def _obtain_session(record: dict, args) -> tuple[str, bool, str]:
    """``(sid, created_here, last_line)``; refuses an unproven session."""
    if args.session:
        if not args.activated:
            raise Refused(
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
            raise Refused(f"--session 不是完整 sid 形态；{problem}")
        return args.session, False, ""
    if not args.create:
        raise Refused("bind 需要 --session <sid> --activated，或 --create 让本工具建一个")
    try:
        made = ops.create_session(_session_name(record, args),
                                  _session_cwd(record, args), timeout=args.timeout)
    except ops.OpFailed as exc:
        raise Refused(str(exc)) from None
    record["session_key"] = made["name"]
    return made["sid"], True, made["last"]


def _session_name(record: dict, args) -> str:
    return args.name or f"{record['role']}-{record['project']}-{record['issue']}"


def _session_cwd(record: dict, args) -> str:
    """Where the new session is created: declared facts, never a guess.

    worker -> the project's ``cwd`` from ``allowlist.json``; qa/at/pm -> the
    declared ``agent.session_root`` (``pm.md`` §3.4's three directories, which do
    not derive from one another).

    A **relative** project ``cwd`` is resolved against the deployment root, not
    the process's working directory (QA 7309923077 P1-5). ``dispatch_cli`` calls
    ``os.path.abspath`` on what it is given, so handing it ``"."`` from an
    allowlist entry would put the worker in whichever directory the PM happened
    to run from -- measured as the exact accident the Issue's addendum records
    (a worker created inside the workbench directory because its name looked
    like the place to put one). The declaration is a fact about the deployment;
    it cannot mean "wherever the caller stands".
    """
    if args.cwd:
        return str(Path(args.cwd).expanduser())
    if record["role"] == "worker":
        try:
            return probe.worker_cwd(_allowlist(args.allowlist), record["project"])
        except LookupError as exc:
            raise Refused(str(exc)) from None
    try:
        return session_root.session_root()
    except session_root.SessionRootMissing as exc:
        raise Refused(str(exc)) from None


def cmd_dispatch(args) -> int:
    """Step 4: the comment and the frame, and nothing else.

    ``--body-file`` is required: the short order is a coordinate plus one line
    (``session_contract.md`` §3.1), and a body typed into a shell loses its
    backticks. The issue body is **not** touched -- ``issue_cli edit`` is the
    supervisor's, and rewriting a requirement from the scheduler is the second
    source of truth the contract forbids.
    """
    record, path = _load_record(args)
    if record["step"] != "bound":
        raise state.StateError(f"dispatch 之前必须是 bound，当前 {record['step']}")
    if not args.body_file:
        raise Refused("dispatch 需要 --body-file（短令正文；不要在 shell 里拼反引号）")
    body = Path(args.body_file).read_text(encoding="utf-8")
    sid = record["session"]
    if args.post_comment:
        _run_comment(record, args, body, sid)
    _send_frame(record, sid, args, body)
    record["step"] = "dispatched"
    state.save(path, record)
    print(f"dispatched → {sid[:16]}…（帧已发出；回退只能归档会话，帧收不回）")
    print("  改 Issue 正文请找 supervisor：issue_cli edit 只给他")
    return EXIT_OK


def _run_comment(record: dict, args, body: str) -> None:
    """Post the short order through ``issue_cli comment``, with the session key."""
    key = record.get("session_key") or ""
    if not key:
        raise Refused("记录里没有会话键名，无法发评论：先 back 到 checked 再 bind")
    try:
        ops.post_comment(record["project"], record["issue"], body, key,
                         dry_run=args.dry_run)
    except ops.OpFailed as exc:
        raise Refused(str(exc)) from None


def _send_frame(record: dict, sid: str, args, body: str) -> str:
    try:
        return ops.send_frame(sid, body, timeout=args.timeout, dry_run=args.dry_run)
    except ops.OpFailed as exc:
        raise Refused(str(exc)) from None


def cmd_back(args) -> int:
    """Walk back one or more steps, archiving only what this tool created."""
    record, path = _load_record(args)
    plan = state.back_plan(record, args.to)
    print(f"回退 {record['step']} → {args.to}：{plan['reason']}")
    if plan["archive"] and record.get("session"):
        if args.dry_run:
            print(f"[dry-run] 归档 {record['session'][:16]}…（可 restore）")
        else:
            _archive(record["session"])
            print(f"  已归档 {record['session'][:16]}…（可 restore；未删除任何文件）")
    if not args.dry_run:
        record["step"] = args.to
        state.save(path, record)
    return EXIT_OK


def _archive(sid: str) -> None:
    try:
        ops.archive(sid)
    except ops.OpFailed as exc:
        raise Refused(str(exc)) from None


# ------------------------------------------------------------------ helpers
def _load_record(args) -> tuple[dict, Path]:
    if not args.project or not args.issue or not args.role:
        raise Refused("这一步需要 --project / --issue / --role（与 start 时相同）")
    path = state.state_path(_runtime_root(), args.project, args.issue, args.role)
    return state.load(path), path


def _thread_key(record: dict, table) -> str:
    try:
        return probe.thread_key(table, record["project"], record["issue"])
    except LookupError as exc:
        raise Refused(str(exc)) from None


def _previous_binding(thread: str, role: str) -> str:
    return probe.describe_previous(thread, role)


# --------------------------------------------------------------------- entry
def build_parser() -> argparse.ArgumentParser:
    """The flags live in :mod:`super_agent.pm_dispatch_cli` (#166).

    Re-exported so ``pm_dispatch.build_parser()`` keeps working for callers that
    already use it, and so this file stays the one import a test needs.
    """
    return pm_dispatch_cli.build_parser()


STEPS = {"start": cmd_start, "check": cmd_check, "bind": cmd_bind,
         "dispatch": cmd_dispatch, "back": cmd_back}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return STEPS[args.cmd](args)
    except Refused as exc:
        print(f"[拒绝] {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except state.StateError as exc:
        print(f"[状态错] {exc}", file=sys.stderr)
        return EXIT_BAD_STATE


if __name__ == "__main__":
    raise SystemExit(main())
