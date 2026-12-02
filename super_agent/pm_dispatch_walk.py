"""``start --auto``: the four-step walk, and where its body comes from (#185).

Why this module exists
----------------------
The dual-mode entry added three things to the shell that are not steps: the walk
that runs ``check -> bind -> dispatch`` inside one process, the rule that says
which file the short order is read from, and the version marker an AT frame must
carry. Together they pushed ``tools/pm_dispatch.py`` past its target, and they
share one property that makes them a module rather than a helper: **they decide
order, not legality**. Every gate still lives in the step it belongs to.

No step function is imported here. :func:`walk_rest` takes the three callables
as arguments, so this module cannot call ``bind`` without being handed the one
the shell uses -- a copy of the chain that drifted from ``pm_dispatch bind``
would be visible at the call site instead of hidden in an import.
"""
from __future__ import annotations

from pathlib import Path

from super_agent import pm_dispatch_flow as flow
from super_agent import pm_dispatch_ops as ops
from super_agent import pm_dispatch_state as state


class WalkRefused(RuntimeError):
    """The walk cannot continue. The step's own refusal is what is reported."""


#: Which state each walked step must find, and the state it leaves behind.
PREVIOUS = {"check": "created", "bind": "checked", "dispatch": "bound"}

def choose_flow(args, table, record: dict, path: Path, *, runtime_root) -> None:
    """Resolve the chain, record it, and fetch the packet when it is AT.

    Resuming a record that already names a chain **re-reads** it: the label can
    have changed since ``start`` (a supervisor switching branches is an explicit
    act, and the engine blocks unfinished work on the same change), so trusting
    the stored value would dispatch under the old chain. The packet is only
    fetched for AT and only once the flow is known -- a standard issue has no
    requirement to approve, and refusing it for a missing packet would be the
    "standard issues get AT gates" mistake the contract names.
    """
    try:
        chosen, note = flow.decide(table, args.project, args.issue,
                                   env_file=args.env_file)
    except flow.FlowRefused as exc:
        raise WalkRefused(str(exc)) from None
    record["flow"] = chosen
    print(f"流程：{chosen}（{note}）")
    if chosen != "at":
        record["packet"] = {}
        state.save(path, record)
        return
    if not args.assignment:
        state.save(path, record)
        raise WalkRefused(
            "AT 单需要 --assignment <assignment_id>：调度包要绑到具体 Assignment，"
            "PM 不替你编一个（引擎按这串编号核版本与交付）")
    try:
        packet_data = flow.fetch_packet(
            args.project, args.issue, args.assignment,
            output=flow.temporary_output(args.issue), env_file=args.env_file,
            projects_file=args.projects_file)
    except (flow.FlowRefused, ops.OpFailed) as exc:
        state.save(path, record)
        raise WalkRefused(str(exc)) from None
    record["packet"] = {
        "requirement_id": packet_data.get("requirement_id"),
        "revision": packet_data.get("revision"),
        "requirement_hash": packet_data.get("requirement_hash"),
        "approval_ref": packet_data.get("approval_ref"),
        "requirement_ref": packet_data.get("requirement_ref"),
        "assignment": args.assignment,
    }
    state.save(path, record)
    print(f"调度包 {packet_data.get('requirement_id')} "
          f"r{packet_data.get('revision')} "
          f"hash={str(packet_data.get('requirement_hash'))[:19]}… "
          f"approval={packet_data.get('approval_ref')}")
    _route(args, record, packet_data, runtime_root=runtime_root)


def _route(args, record: dict, packet_data: dict, *, runtime_root) -> None:
    """Ask the router for the first hop and keep its task text.

    The router is the **only** place that reads ``review_policy`` and the QA
    reject streak (``pm_router.next_route``); this step forwards the packet and
    prints the answer. When the answer names a different role than ``--role``
    the record is refused rather than rewritten: ``start`` created the record
    under one role, and a dispatch to another would bind a session nobody asked
    for. The message says which role to re-run with, because the caller cannot
    infer it from the route alone.
    """
    try:
        route = flow.start_route(packet_data)
        task_path = flow.task_file(runtime_root, record["project"],
                                   record["issue"], record["role"])
        flow.write_task(task_path, route)
    except flow.FlowRefused as exc:
        raise WalkRefused(str(exc)) from None
    target = str(route.get("target_role") or "")
    print(f"路由：{route.get('action')} → {target}/{route.get('stage')}"
          f"（{route.get('session')}）")
    print(f"  短令：{task_path}")
    if target and target != record["role"]:
        raise WalkRefused(
            f"路由器指向 {target}，但本记录是给 {record['role']} 的："
            f"用 --role {target} 重新 start 这一单，不要在一个记录上换角色")


def record_bind(record: dict, path: Path, *, thread: str, sid: str,
                created_here: bool, previous: str, bind, emit, name: str,
                cfg: dict) -> None:
    """Write the binding and advance the record -- the non-preview half of ``bind``.

    ``bind`` and ``emit`` are passed in rather than imported, for the same reason
    the walk takes its step callables: this module decides *order and rehearsal
    rules*, not which ledger writer the deployment uses.

    The order is ledger, then the event, then the record. Writing the maps alone
    is what #187 found: the engine rebuilds assignments from the **event
    stream** (``session_events.replay`` -> ``assignments.live_bindings``), so a
    binding that never emitted ``session.bound`` is invisible to it and every
    delivery goes unmatched while nothing reports an error. The map write is a
    cross-check, not the source of truth.

    ``emit`` failing propagates **before** the record advances: a record saying
    ``bound`` while the stream has no row would make the next run skip the step
    that is still missing, and the silence would come back one level deeper.

    A session **this step created** is written into the record before either
    write is attempted (QA 7352241479 P1-1). Saving only on success lost the id
    it had just created, so re-running ``bind --create`` built a second session
    and orphaned the first -- the maps held the new sid, ``events.jsonl`` held
    the old ``session.created``, and nothing named it. ``step`` stays where it
    was, so the retry still starts at ``checked`` and ``obtain`` hands back this
    same sid instead of creating.

    A sid the operator supplied is **not** saved on failure: it is still in
    their hands, nothing is orphaned, and leaving the record untouched is what
    keeps "a failed bind changed nothing" true for that case.
    """
    if created_here:
        record.update(session=sid, session_created_here=True)
    try:
        bind(thread, record["role"], sid, name=name, cfg=cfg)
        emit("session.bound", cfg=cfg, issue=int(record["issue"]),
             role=record["role"], sid=sid, **({"key": name} if name else {}))
    except (OSError, RuntimeError) as exc:
        if created_here:
            state.save(path, record)
            kept = f"本次会话 {sid[:16]}… 已写进记录，重跑 bind 会复用它，不会再建一个"
        else:
            kept = f"会话 {sid[:16]}… 未被记录，重跑不会新建"
        raise WalkRefused(
            f"session.bound 未落盘（map 可能已落、流没落）；{kept}：{exc}") from None
    record.update(session=sid, session_created_here=bool(created_here))
    state.advance(record, "bound")
    state.save(path, record)


def record_check(args, record: dict, path: Path, *, thread: str, sid: str,
                 decided: dict) -> None:
    """Write (or, under ``--dry-run``, only report) what ``check`` concluded.

    One rule for all three steps (QA 7338443485 P0): a rehearsal prints and
    writes nothing. ``check`` is the step that made this easy to miss -- its
    advance looks like bookkeeping, but the record's ``step`` is what the
    engine and the next run read, so a rehearsal that moved it would make the
    issue look checked when nobody had confirmed anything.
    """
    printed = [f"{record['role']}：{'已绑定 ' + sid[:16] + '…' if sid else '未绑定'}"]
    printed.append(f"结论：{decided['verdict']} —— {decided['reason']}")
    if getattr(args, "dry_run", False):
        print("\n".join([f"{record['step']}（演练，未推进）  单 {thread}"]
                         + printed + ["[dry-run] 本次演练：绑定与状态未落"]))
        return
    if record["step"] == "created":
        state.advance(record, "checked")
    state.save(path, record)
    print("\n".join([f"{record['step']} → checked  单 {thread}"] + printed))


def walk_rest(args, record: dict, path: Path, steps: dict) -> None:
    """Run the steps this record has not reached, from where it stands.

    Re-reading rather than passing one dict around is the point: each step writes
    its own record (they are separate commands normally), so a walk that kept a
    stale copy would let ``bind`` run on a record ``check`` had just updated --
    and the gate verdict ``check`` writes is exactly what ``bind`` reads.

    **Resuming is the reason this is a walk and not three calls** (QA
    7337724052 P1). The first version always started at ``check``, so a run that
    stopped after ``check`` refused left a record no later ``--auto`` could
    continue: ``check`` demands ``created``. The record's own ``step`` says which
    gate has already passed, so the walk starts at its successor. ``dispatched``
    is "already done" and returns without running anything -- re-sending a frame
    is the one side effect this tool cannot take back.

    ``steps`` maps ``"check"/"bind"/"dispatch"`` to the shell's own functions. A
    step that refuses raises out of here with its own message; the record keeps
    whatever it wrote, which is "got as far as bind" instead of "did nothing".

    Under ``--dry-run`` the walk is a **rehearsal**: it calls every remaining
    step (each one prints what it would do and writes nothing, QA 7338443485 P0)
    but stops checking the per-step preconditions, because nothing advances them.
    Checking them would make a rehearsal fail at the second step of a record that
    is perfectly dispatchable -- measured before this branch existed.
    """
    pending = _pending(record["step"])
    if not pending:
        print(f"  记录已是 {record['step']}：没有剩余步骤（重派请先 back）")
        return
    rehearsal = bool(getattr(args, "dry_run", False))
    if pending[0] != "check":
        print(f"  从当前 {record['step']} 继续：" + " → ".join(pending))
    if rehearsal:
        # A rehearsal prints the path, not a dry step call: each step's own
        # precondition ("bind 之前必须是 checked") reads the record, and a
        # rehearsal deliberately does not advance it -- so calling them would
        # fail at the second one. What the operator needs from a preview is the
        # route and the gate verdict, both of which ``check`` already printed.
        print("  [dry-run] 演练路径：" + " → ".join(pending) + "（状态不推进）")
        print("  [dry-run] 本次演练：绑定与状态未落")
        return
    for step in pending:
        current = state.load(path)
        if current["step"] != PREVIOUS[step]:
            raise state.StateError(
                f"{step} 之前必须是 {PREVIOUS[step]}，当前 {current['step']}")
        steps[step](args)
        after = state.load(path)
        print(f"  {step} ✓ → {after['step']}（{path.name}）")


def _pending(step: str) -> tuple[str, ...]:
    """The steps still to run after the state ``step``, in order.

    Derived from the record rather than from the flags: a caller that re-runs
    the same command gets the continuation, and one that asks for a step whose
    gate has not been reached is refused by that step's own precondition.
    ``bound`` names the state, not the step -- the mapping is
    "state -> next step", and it is the inverse of :data:`PREVIOUS`.
    """
    order = ("check", "bind", "dispatch")
    states = ("created", "checked", "bound")
    if step not in states:
        return ()
    return order[states.index(step):]


def body_source(record: dict, args, *, runtime_root: Path) -> tuple[str, str]:
    """``(body_file, marker)`` -- the short order and the version it belongs to.

    ``--from-router`` reads the task text the router wrote at ``start``, so the
    PM never retypes what the engine will match a delivery against. A standard
    record refuses the flag: there is no packet to route, and accepting it would
    let a standard dispatch believe it was versioned.
    """
    if not args.from_router:
        if not args.body_file:
            raise WalkRefused(
                "dispatch 需要 --body-file（短令正文；不要在 shell 里拼反引号）")
        return args.body_file, marker_for(record)
    if record.get("flow") != "at":
        raise WalkRefused("--from-router 只用于 AT 单：standard 单没有需求包可路由")
    task = flow.task_file(runtime_root, record["project"], record["issue"],
                          record["role"])
    if not task.is_file():
        raise WalkRefused(f"路由器短令不存在：{task}。先 review 生成的 task 是否已写盘")
    return str(task), marker_for(record)


def with_marker(body: str, marker: str) -> str:
    """``body`` with the requirement marker appended, at most once.

    Both the archive comment and the frame go through this (QA 7337724052
    P2-2): the contract requires the marker on an AT dispatch's prose, and the
    ``--from-router`` body already contains it -- appending a second copy would
    make ``requirements.event_reference`` see two matches and refuse the text as
    ambiguous. "Already there" is therefore the normal case, not an error.
    """
    if marker and marker not in body:
        return f"{body.rstrip()}\n\n{marker}\n"
    return body


def marker_for(record: dict) -> str:
    """The recorded packet's version marker, or ``""`` for a standard record.

    Copied from the packet ``start`` stored, never recomputed: a marker built
    from a re-read projection could name a revision that arrived after the
    decision to dispatch, and the engine compares it against the Assignment.
    """
    if record.get("flow") != "at":
        return ""
    held = record.get("packet") or {}
    try:
        return flow.marker(held)
    except flow.FlowRefused as exc:
        raise WalkRefused(str(exc)) from None
