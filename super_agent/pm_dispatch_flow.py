"""Which chain this issue follows, and the AT half of it (#185).

Why this module exists
----------------------
A PM dispatch had two command chains and no rule for choosing between them: a
``flow:standard`` issue went ``start -> check -> bind -> dispatch``, an
``flow:at`` issue went ``requirements packet -> pm_router -> dispatch_cli``. The
choice, and the name of each step, lived in the PM's memory, which is the error
surface #185 is about.

The *decisions* stay where they already are:

* which flow an issue follows -- :mod:`super_agent.flow`, whose ``from_labels``
  refuses two ``flow:*`` labels and whose ``resolve`` falls back to the project's
  ``at_mode``. A second copy here would be a third answer;
* whether a packet may be dispatched -- ``requirements.dispatch_packet``, which
  refuses an unapproved revision and names the reason. This module never
  approves anything: approval is the supervisor's fence, and a PM that could
  write one would be the second source of truth the contract forbids;
* the first hop -- ``pm_router.next_route``, which reads ``review_policy`` and
  the QA-reject streak.

What this module adds is **the call order**: read labels, pick the chain, fetch
the packet, ask the router for the first hop. It performs no dispatch itself --
the shell does that, after this module has said which role and stage come next.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from super_agent import flow as flow_mod
from super_agent import issue_transport, pm_router
from super_agent import pm_dispatch_ops as ops
from super_agent import requirements as req
from super_agent import role_config as roles_mod


class FlowRefused(RuntimeError):
    """The chain cannot be chosen, or the AT half cannot proceed."""


def resolve(labels, *, default_at: bool) -> tuple[str, str]:
    """``(flow, note)``. The two-label conflict is a stop, not a tie-break.

    ``flow.from_labels`` raises :class:`flow.FlowError` for an issue carrying
    both labels; the engine stops on the same exception and hands the issue to
    the supervisor (``session_contract.md`` §4). Re-deciding it here -- "the one
    added last wins" -- would make the scheduler and the engine disagree about
    one issue, and the engine's answer is the one the assignments follow.
    """
    try:
        selected = flow_mod.from_labels(labels)
    except flow_mod.FlowError as exc:
        raise FlowRefused(
            f"{exc}：本工具不替你选，停止派单并交 supervisor 定分支") from None
    if selected:
        return selected, f"按 Issue 标签 flow:{selected}"
    chosen = flow_mod.AT if default_at else flow_mod.STANDARD
    return chosen, f"无 flow:* 标签，回退项目 at_mode={bool(default_at)}"


def labels_of(repo: str, issue, *, env_file: str | None = None) -> list:
    """The issue's labels, read through the same transport the CLI uses.

    ``repo`` is ``owner/repo`` -- the caller already has it from the allowlist
    entry (``probe.thread_key``), so nothing here repeats the project table.
    """
    got = issue_transport.call(
        "GET", f"/repos/{repo}/issues/{int(issue)}",
        env_file=env_file, table=roles_mod.load())
    if not isinstance(got, dict):
        raise FlowRefused(f"读不出 #{int(issue)} 的标签：响应不是对象")
    return got.get("labels") or []


def decide(table, project: str, issue, *, env_file: str | None = None) -> tuple[str, str]:
    """``(flow, note)`` for one issue, label first and ``at_mode`` second.

    The project entry is read from the allowlist, the same table the dispatch
    gate consults; a project missing from it is refused there, so this only has
    to read the declared default.
    """
    from super_agent import pm_dispatch_probe as probe
    entry = probe.entry_of(table, project)
    default_at = bool(entry.get("at_mode", False))
    repo = str(entry.get("repo") or "")
    if not repo:
        raise FlowRefused(f"项目 {project} 在 allowlist 里没有 repo，无法读 flow 标签")
    return resolve(labels_of(repo, issue, env_file=env_file), default_at=default_at)


def packet(path: str | Path) -> dict:
    """Read a packet file the requirements CLI wrote.

    Absent or malformed is an error: a packet that cannot be read would let the
    router run on an empty dict, and every ``review_policy`` question would then
    answer "no QA" -- the one wrong direction.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FlowRefused(f"调度包不存在：{path}") from None
    except (OSError, ValueError) as exc:
        raise FlowRefused(f"调度包读不出：{path}（{type(exc).__name__}: {exc}）") from None
    if not isinstance(data, dict) or not data.get("requirement_id"):
        raise FlowRefused(f"调度包结构不对：{path}")
    return data


def fetch_packet(project: str, issue, assignment: str, *, output: Path,
                 env_file: str = "", projects_file: str = "",
                 timeout: int = 120) -> dict:
    """The approved packet, syncing **once** only after a failure.

    The order is ``pm.md`` §1's: try the stored projection, and if it refuses,
    sync once and retry. Syncing first would rewrite the projection on every
    dispatch; retrying forever would hide the difference between "stale" and
    "not approved".
    """
    attempt = {"project": project, "issue": issue, "assignment": assignment,
               "output": output, "env_file": env_file,
               "projects_file": projects_file, "timeout": timeout}
    try:
        ops.requirement_packet(sync=False, **attempt)
    except ops.OpFailed as first:
        try:
            ops.requirement_sync(project=project, issue=issue, env_file=env_file,
                                 projects_file=projects_file, timeout=timeout)
            ops.requirement_packet(sync=False, **attempt)
        except ops.OpFailed as second:
            raise FlowRefused(_explain(str(second) or str(first))) from None
    return packet(output)


def _explain(detail: str) -> str:
    """Turn the requirements CLI's refusal into the PM's next action.

    Two sentences, because two different things are being refused: an
    unapproved revision (wait for the supervisor) and everything else (read the
    original refusal). Guessing which one it was from a substring would make a
    new failure read as "not approved yet" and silently wait for ever.
    """
    text = str(detail or "")
    if "not approved" in text or "READY but not approved" in text:
        return (f"需求包还没被批准：{text}。先等 supervisor 批准 revision，"
                f"本工具不替 SR 批")
    return f"取调度包失败：{text}"


def start_route(packet_data: dict) -> dict:
    """The first hop for a fresh AT dispatch, from the router's own function.

    The router is imported, not re-run as a subprocess: ``next_route`` is pure
    for the ``start`` event (the streak only gates ``reject``), and one import
    keeps the packet the router reads identical to the one just fetched.
    """
    review = packet_data.get("review_policy") or {}
    if not isinstance(review, dict):
        raise FlowRefused("调度包的 review_policy 不是对象，拒绝路由")
    try:
        return pm_router.next_route(packet_data, "start")
    except pm_router.RouteError as exc:
        raise FlowRefused(f"路由器拒绝这一包：{exc}") from None


def marker(packet_data: dict) -> str:
    """The version marker the dispatched body must carry, copied verbatim."""
    try:
        return req.reference_marker(packet_data)
    except (KeyError, TypeError) as exc:
        raise FlowRefused(f"调度包缺版本字段，无法生成标记：{exc}") from None


def task_file(root: Path, project: str, issue, role: str) -> Path:
    """Where the router's task text is kept between ``start`` and ``dispatch``.

    Under the runtime root beside the record, not under a temp dir: the two
    steps are separate processes, and a temp file is one cleanup away from
    "dispatch has nothing to send". The name mirrors the record's key.
    """
    from super_agent import pm_dispatch_state as state
    out = state.state_dir(root) / (
        f"{project}-{int(issue)}-{role}-task.txt".replace("/", "_"))
    return out


def write_task(path: Path, route: dict) -> None:
    text = str(route.get("task") or "")
    if not text.strip():
        raise FlowRefused("路由器没有给出 task 正文，拒绝写空短令")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text + "\n", encoding="utf-8")
    tmp.replace(path)


def temporary_output(issue) -> Path:
    """A packet path that does not collide between issues.

    ``tempfile`` rather than a literal directory (hard constraint 4); the
    packet is read immediately and never depended on afterwards, so a temp
    file is the right lifetime.
    """
    return Path(tempfile.gettempdir()) / f"pm-dispatch-packet-{int(issue)}.json"
