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

from super_agent import agent_config, close_unbind, pm_dispatch_cli, session_ledger
from super_agent import pm_dispatch_ops as ops
from super_agent import pm_dispatch_probe as probe
from super_agent import pm_dispatch_session as session_ops
from super_agent import pm_dispatch_state as state
from super_agent import pm_dispatch_walk as walk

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
    """Step 1: choose project, issue and role; decide which chain runs.

    The project list is ``allowlist.json``'s, and the count of projects known
    only to the GitHub project table is reported so the gap is visible rather
    than surprising (hard constraint 2: no project name in code).

    **The chain is decided here, once** (#185). ``flow:at`` and
    ``flow:standard`` used to be two command sequences the PM picked from
    memory; now the same ``start`` reads the issue's labels, asks
    :mod:`super_agent.flow`, and records the answer. A two-label conflict stops
    with the supervisor named, and no label falls back to the project's
    ``at_mode`` -- both are the engine's own rules, forwarded rather than
    re-decided.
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
    # Which chain runs, and what an AT step must fetch first, is the flow
    # module's answer (#185). The shell only passes what it already holds, and
    # keeps its single refusal type at the boundary.
    try:
        walk.choose_flow(args, table, record, path, runtime_root=_runtime_root())
        if args.auto:
            walk.walk_rest(args, record, path, STEP_FUNCS)
    except walk.WalkRefused as exc:
        raise Refused(str(exc)) from None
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
    # Whether a rehearsal may advance the record is the walk's rule (QA
    # 7338443485 P0); this step only reports what it decided.
    walk.record_check(args, record, path, thread=thread, sid=sid,
                      decided=decided)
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
    if args.dry_run:
        # QA 7338443485 P0 with SR 7338482694 choosing ①: a rehearsal must leave
        # the ledger and the record where they were. ``bind_session`` writes
        # ``issue_sessions.json`` -- the map the engine reads to find a worker --
        # and a preview that wrote it would make the next real dispatch look
        # already bound while nothing was ever sent.
        print(f"[dry-run] 本次演练：绑定与状态未落（未写绑定，记录仍是 {record['step']}）")
        print(f"[dry-run] 会绑定 {thread} {record['role']} = {sid[:16]}…")
        print(f"  {previous}")
        return EXIT_OK
    walk.record_bind(record, path, thread=thread, sid=sid,
                     created_here=created_here, previous=previous,
                     bind=session_ledger.bind_session,
                     emit=session_ledger.emit,
                     name=record.get("session_key") or "", cfg=_cfg())
    print(f"bound {thread} {record['role']} = {sid[:16]}…")
    print(f"  {previous}")
    if output:
        print(f"  建会话输出末行：{output}")
    return EXIT_OK


def _obtain_session(record: dict, args) -> tuple[str, bool, str]:
    """``(sid, created_here, last_line)``; ``SessionRefused`` -> ``Refused``."""
    return _op(session_ops.obtain, record, args,
               allowlist=lambda: _allowlist(args.allowlist),
               create=ops.create_session)


def cmd_dispatch(args) -> int:
    """Step 4: the comment and the frame, and nothing else.

    ``--body-file`` is required: the short order is a coordinate plus one line
    (``session_contract.md`` §3.1), and a body typed into a shell loses its
    backticks. The issue body is **not** touched -- ``issue_cli edit`` is the
    supervisor's, and rewriting a requirement from the scheduler is the second
    source of truth the contract forbids.

    On an ``at`` record the frame additionally carries the requirement marker
    copied from the packet ``start`` recorded (#185): the engine rejects a
    delivery without it, so a chain that could send one would be a chain that
    looks done and never reaches QA.
    """
    record, path = _load_record(args)
    if record["step"] != "bound":
        raise state.StateError(f"dispatch 之前必须是 bound，当前 {record['step']}")
    try:
        body_file, marker = walk.body_source(record, args,
                                             runtime_root=_runtime_root())
    except walk.WalkRefused as exc:
        raise Refused(str(exc)) from None
    body = Path(body_file).read_text(encoding="utf-8")
    sid = record["session"]
    if args.post_comment:
        _run_comment(record, args, body, marker)
    _send_frame(record, sid, args, body, marker)
    if args.dry_run:
        # QA 7338443485 P0, SR 7338482694 ①: a preview that advanced the record
        # would mark the issue "dispatched" while no frame was delivered -- and
        # the next real run would then find nothing left to do (``_pending``
        # returns empty for ``dispatched``). The state is what the engine reads
        # to decide "already handled", so it stays where the real run left it.
        print(f"[dry-run] 本次演练：绑定与状态未落（记录仍是 {record['step']}，帧未发出）")
        print("  去掉 --dry-run 再跑同一条命令即真派单")
        return EXIT_OK
    state.advance(record, "dispatched")
    state.save(path, record)
    print(f"dispatched → {sid[:16]}…（帧已发出；回退只能归档会话，帧收不回）")
    if record.get("flow") == "at":
        held = record.get("packet") or {}
        print(f"  AT：{held.get('requirement_id')} r{held.get('revision')} "
              f"approval={held.get('approval_ref')}；版本标记已随帧发出")
    print("  改 Issue 正文请找 supervisor：issue_cli edit 只给他")
    return EXIT_OK


def _op(fn, *args, **kwargs):
    """Run one external command; this tool has **one** refusal type at its edge.

    ``ops`` raises ``OpFailed`` and ``session_ops`` raises ``SessionRefused``;
    both become ``Refused`` here. Spelling the conversion out per call site was
    three chances for a step to let a traceback through instead -- and one of
    them did, before QA 7352241479 P1-1 read it.
    """
    try:
        return fn(*args, **kwargs)
    except (ops.OpFailed, session_ops.SessionRefused) as exc:
        raise Refused(str(exc)) from None


def _run_comment(record: dict, args, body: str, marker: str = "") -> None:
    """Post the short order through ``issue_cli comment``, with the session key.

    Whether the body must carry the version marker is :func:`walk.with_marker`'s
    answer, so the comment and the frame are marked by one rule (QA 7337724052
    P2-2).
    """
    key = record.get("session_key") or ""
    if not key:
        raise Refused("记录里没有会话键名，无法发评论：先 back 到 checked 再 bind")
    # The project value goes through **unchanged**: ``issue_cli`` accepts either
    # table's key and resolves it itself (SR 7343143690). Keeping the mapping in
    # one place is what stops the two readers from disagreeing again.
    _op(ops.post_comment, record["project"], record["issue"],
        walk.with_marker(body, marker), key,
        projects_file=getattr(args, "projects_file", "") or "",
        allowlist=getattr(args, "allowlist", "") or "",
        env_file=getattr(args, "env_file", "") or "",
        dry_run=args.dry_run)


def _send_frame(record: dict, sid: str, args, body: str, marker: str = "") -> str:
    if marker:
        return _op(ops.send_frame_with_marker, sid, body, marker,
                   timeout=args.timeout, dry_run=args.dry_run)
    return _op(ops.send_frame, sid, body, timeout=args.timeout,
               dry_run=args.dry_run)


def cmd_back(args) -> int:
    """Walk back one or more steps, archiving only what this tool created.

    An archive also ends this role's claim on the thread (``close_unbind``).
    ``close`` and this step are the only two places a session leaves, so they
    are the only two that can end a binding; leaving it here was measured - a
    ``back`` after a failed dispatch archived the session and kept the row, and
    the thread then looked live forever with nothing that could clear it
    (``binding still registered``, #196).
    """
    record, path = _load_record(args)
    plan = state.back_plan(record, args.to)
    print(f"回退 {record['step']} → {args.to}：{plan['reason']}")
    sid = str(record.get("session") or "")
    if plan["archive"] and sid and args.dry_run:
        print(f"[dry-run] 归档 {sid[:16]}…（可 restore）")
    elif plan["archive"] and sid:
        # Archive first, forget second: a failed archive leaves a live session,
        # and forgetting it first would lose the only handle on it (#188 r3).
        _op(ops.archive, sid)
        state.forget_session(record)
        # Report, never raise: the archive cannot be undone, so refusing here
        # would leave the map and the archive disagreeing about what happened.
        try:
            thread = probe.thread_key(_allowlist(), record["project"], record["issue"])
            if close_unbind.unbind_one(thread, record["role"]):
                print(f"  已解绑 {thread} {record['role']}")
        except (LookupError, Refused) as exc:
            print(f"  [警告] 未解绑（线程键读不出：{exc}）", file=sys.stderr)
        print(f"  已归档 {sid[:16]}…（可 restore；未删除任何文件）")
    if not args.dry_run:
        record["step"] = args.to
        state.save(path, record)
    return EXIT_OK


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

#: The walked steps, as the shell's own functions. Built here -- after every one
#: is defined -- and passed to the walk, so the module that decides order cannot
#: hold a second copy of the chain that drifts from these.
STEP_FUNCS = {name: STEPS[name] for name in ("check", "bind", "dispatch")}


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
    except walk.WalkRefused as exc:
        # The walk owns its refusals; ``main`` is the one place that turns any
        # refusal into an exit code.
        print(f"[拒绝] {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
