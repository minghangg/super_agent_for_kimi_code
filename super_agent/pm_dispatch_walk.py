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


def walk_rest(args, record: dict, path: Path, steps: dict) -> None:
    """Run the remaining steps, re-reading the record between them.

    Re-reading rather than passing one dict around is the point: each step writes
    its own record (they are separate commands normally), so a walk that kept a
    stale copy would let ``bind`` run on a record ``check`` had just updated --
    and the gate verdict ``check`` writes is exactly what ``bind`` reads.

    ``steps`` maps ``"check"/"bind"/"dispatch"`` to the shell's own functions. A
    step that refuses raises out of here with its own message; the record keeps
    whatever it wrote, which is "got as far as bind" instead of "did nothing".
    """
    for step in ("check", "bind", "dispatch"):
        current = state.load(path)
        if current["step"] != PREVIOUS[step]:
            raise state.StateError(
                f"{step} 之前必须是 {PREVIOUS[step]}，当前 {current['step']}")
        steps[step](args)
        after = state.load(path)
        print(f"  {step} ✓ → {after['step']}（{path.name}）")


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
