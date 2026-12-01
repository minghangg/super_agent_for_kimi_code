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
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from super_agent import agent_config            # noqa: E402
from super_agent import allowlist as allowlist_mod  # noqa: E402
from super_agent import ctx_gate               # noqa: E402
from super_agent import pm_dispatch_state as state  # noqa: E402
from super_agent import session_ledger         # noqa: E402
from super_agent import session_root           # noqa: E402

#: The dispatcher's own success line (``dispatch_cli.activate_session``). Matching
#: it is how "the session is really up" is decided; exit code 0 is not enough,
#: because a warm-up that never started still exits 0.
ACTIVATED_RE = re.compile(r"^\[dispatch\] activated \(", re.M)

#: Roles this tool may bind. ``pm`` and ``at`` are declared for completeness of
#: the record, but a PM scheduling itself or an AT is not a dispatch.
BINDABLE = ("worker", "qa", "at", "pm")

EXIT_OK = 0
EXIT_REFUSED = 3
EXIT_BAD_STATE = 4


class Refused(RuntimeError):
    """The step cannot run. Printed with the reason and a non-zero code."""


# ---------------------------------------------------------------- environment
def _cfg() -> dict:
    from super_agent import config as config_mod
    return config_mod.load(overrides=agent_config.overrides())


def _allowlist(path: str | None = None) -> allowlist_mod.ProjectAllowlist:
    raw = (path or "").strip() or agent_config.allowlist_file()
    if not raw:
        raw = str(ROOT / "config" / "allowlist.json")
    table = allowlist_mod.load(raw)
    if table.data is None:
        raise Refused(f"allowlist 不可用：{table.load_error or table.path}")
    return table


def _runtime_root() -> Path:
    from super_agent import config_paths
    root, _note = config_paths.runtime_root(_cfg())
    return root


def _ctx_json(sid: str) -> dict:
    """Ask the gate for one session, as JSON. Its thresholds come from config.

    A subprocess rather than an import for the same reason ``dispatch_cli`` does
    it: this keeps the tool's import graph small, and the gate's own entry prints
    the WARN lines that explain a misconfigured threshold.
    """
    cmd = [sys.executable, "-m", "super_agent.ctx_gate", "--id", sid, "--json",
           "--role", "pm"]
    try:
        got = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except Exception as exc:  # noqa: BLE001  a gate that cannot run is not a pass
        raise Refused(f"ctx 门禁调不起来：{type(exc).__name__}: {exc}") from None
    line = (got.stdout or "").strip().splitlines()
    if not line:
        raise Refused(f"ctx 门禁无输出（rc={got.returncode}）：{(got.stderr or '').strip()}")
    try:
        return json.loads(line[-1])
    except ValueError as exc:
        raise Refused(f"ctx 门禁输出不是 JSON：{line[-1][:200]}（{exc}）") from None


# --------------------------------------------------------------------- steps
def cmd_start(args) -> int:
    """Step 1: choose project, issue and role; show what is already recorded.

    The project list is ``allowlist.json``'s, and the count of projects known
    only to the GitHub project table is reported so the gap is visible rather
    than surprising (hard constraint 2: no project name in code).
    """
    table = _allowlist(args.allowlist)
    projects = sorted((table.data or {}).get("projects", {}))
    if args.list:
        for name in projects:
            entry = table.project(name) or {}
            print(f"{name}\t{entry.get('repo', '')}\t{entry.get('cwd', '')}"
                  f"\tmode={entry.get('mode', '')}")
        extra = _projects_not_in_allowlist(projects)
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
    record = state.new_record(args.project, args.issue, args.role)
    path = state.state_path(_runtime_root(), args.project, args.issue, args.role)
    if path.is_file():
        previous = state.load(path)
        record = previous
        print(f"已有记录：{previous['step']}（{previous['updated_at']}）"
              f"，session={previous.get('session') or '无'}")
        print("  继续下一步，或用 back 回退；要重来请 back 到 created")
    else:
        state.save(path, record)
        print(f"新建记录：{record['step']} → {path}")
    entry = table.project(args.project) or {}
    print(f"项目 {args.project}：repo={entry.get('repo')}  cwd={entry.get('cwd')}")
    print(f"角色 {args.role}；单号 #{int(args.issue)}")
    return EXIT_OK


def _projects_not_in_allowlist(known: list) -> list:
    """Projects the GitHub table knows and the allowlist does not.

    Reported, not listed: a dispatch goes through the allowlist, so showing one
    of these in the pickable set would promise something the gate refuses. Both
    tables are deployment data and neither is copied into this file (hard
    constraint 2).
    """
    table = agent_config.projects()
    if not table:
        raw = agent_config.projects_file()
        if raw and Path(raw).is_file():
            try:
                data = json.loads(Path(raw).read_text(encoding="utf-8"))
                table = {str(k).lower(): str(v)
                         for k, v in (data.get("projects") or {}).items()}
            except (OSError, ValueError):
                table = {}
    return sorted(name for name in table if name not in set(known))


def cmd_check(args) -> int:
    """Step 2: what this issue already has bound, and what the gate says.

    Four outcomes, and they are different answers, not one answer with a tone:
    ``reuse`` (a live one-shot under the ctx line), ``create`` (nothing usable),
    ``refuse`` (something is there but the gate will not let it take more work),
    ``blocked`` (the gate itself could not answer -- never read as "fine").
    """
    record, path = _load_record(args)
    thread = _thread_key(record, _allowlist(args.allowlist))
    bound = _bound_sessions(thread)
    lines = [f"{record['step']} → checked  单 {thread}"]
    verdict = "create"
    sid, why = bound.get(record["role"], ("", "该单没有这一角色的绑定"))
    if sid:
        try:
            gate = _ctx_json(sid)
        except Refused as exc:
            # The gate could not answer. That is "blocked", never "create": a
            # session is bound, so creating a second one would leave two workers
            # on one position with nothing to say which one the engine reads.
            gate = {}
            verdict = "blocked"
            why = f"门禁答不出（{exc}）；已有一个绑定，先人工确认它是不是活的"
            lines.append(f"  已绑定 {record['role']} = {sid[:16]}…")
        else:
            record["gate"] = {"verdict": gate.get("verdict"), "code": gate.get("code"),
                              "msg": gate.get("msg"), "kind": gate.get("kind")}
            if gate.get("code") == 0:
                verdict = "reuse"
                why = f"复用：{gate.get('kind')} ctx 放行（{gate.get('msg')}）"
            else:
                verdict = "refuse"
                why = f"阻断：{gate.get('msg')}（rc={gate.get('code')}）"
            lines.append(f"  已绑定 {record['role']} = {sid[:16]}…")
    else:
        lines.append("  未绑定")
    record["notes"].append(f"check verdict={verdict}: {why}")
    state.advance(record, "checked")
    state.save(path, record)
    lines.append(f"结论：{verdict} —— {why}")
    print("\n".join(lines))
    return EXIT_OK


def cmd_bind(args) -> int:
    """Step 3: bind one session, after proving it came up.

    Two refusals protect the ordering (``pm.md`` §3.4, hard constraints 5 and 6):

    * ``--session`` must already be up. A session given here is accepted only
      with ``--activated`` (the operator read the ``activated (`` line) or when
      this tool created it in the same run and saw the line itself;
    * ``--create`` runs :func:`create_session` and requires the ``activated (``
      marker in its output. Exit code 0 alone proves nothing.
    """
    record, path = _load_record(args)
    if record["step"] != "checked":
        raise state.StateError(f"bind 之前必须是 checked，当前 {record['step']}")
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
        return args.session, False, ""
    if not args.create:
        raise Refused("bind 需要 --session <sid> --activated，或 --create 让本工具建一个")
    cwd = _session_cwd(record, args)
    out = _dispatch_create(record, cwd, args)
    return out["sid"], True, out["last"]


def _session_cwd(record: dict, args) -> str:
    """Where the new session is created: declared facts, never a guess.

    worker -> the project's ``cwd`` from ``allowlist.json``; qa/at/pm -> the
    declared ``agent.session_root`` (``pm.md`` §3.4's three directories, which do
    not derive from one another).
    """
    if args.cwd:
        return str(Path(args.cwd).expanduser())
    if record["role"] == "worker":
        entry = _allowlist(args.allowlist).project(record["project"]) or {}
        cwd = str(entry.get("cwd") or "")
        if not cwd:
            raise Refused(f"项目 {record['project']} 在 allowlist 里没有 cwd")
        return cwd
    try:
        return session_root.session_root()
    except session_root.SessionRootMissing as exc:
        raise Refused(str(exc)) from None


def _dispatch_create(record: dict, cwd: str, args) -> dict:
    """Create + warm up, and prove it by the marker line, not the exit code."""
    name = args.name or f"{record['role']}-{record['project']}-{record['issue']}"
    cmd = [sys.executable, "-m", "super_agent.dispatch_cli", "--cwd", cwd,
           "--name", name, "--create-session", "--detach", "--timeout", "300"]
    try:
        got = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
    except subprocess.TimeoutExpired:
        raise Refused(
            f"建会话超时（{args.timeout}s）：未看到 activated，按失败处理，不 bind。"
            f"可用 --session <sid> --activated 接手一个已起的会话") from None
    except Exception as exc:  # noqa: BLE001
        raise Refused(f"建会话失败：{type(exc).__name__}: {exc}") from None
    blob = f"{got.stdout or ''}\n{got.stderr or ''}"
    if not ACTIVATED_RE.search(blob):
        tail = (blob.strip().splitlines() or ["(无输出)"])[-1]
        raise Refused(f"没有看到 `[dispatch] activated (`；rc={got.returncode}；末行：{tail}")
    sid = _extract_sid(got.stdout or "") or _extract_sid(got.stderr or "")
    if not sid:
        raise Refused(f"activated 已出现但输出里找不到 sid；请手工 --session 绑定。"
                      f"输出末尾：{(blob.strip().splitlines() or [''])[-1]}")
    record["session_key"] = name
    return {"sid": sid, "last": (blob.strip().splitlines() or [""])[-1]}


SID_RE = re.compile(r"session_[0-9a-f-]{20,}")


def _extract_sid(text: str) -> str:
    found = SID_RE.findall(text or "")
    return found[-1] if found else ""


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


def _run_comment(record: dict, args, body: str, sid: str) -> None:
    """Post the short order through ``issue_cli comment``, with the session key."""
    key = record.get("session_key") or ""
    if not key:
        raise Refused("记录里没有会话键名，无法发评论：先 back 到 checked 再 bind")
    tmp = Path(tempfile.gettempdir()) / f"pm_dispatch-{record['issue']}-{sid[:8]}.md"
    tmp.write_text(body, encoding="utf-8")
    cmd = [sys.executable, "-m", "super_agent.issue_cli", "comment",
           "--role", "pm", "--project", record["project"],
           "--issue", str(record["issue"]), "--body-file", str(tmp),
           "--session-key", key]
    if args.dry_run:
        cmd.append("--dry-run")
    got = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if got.returncode != 0:
        raise Refused(f"发评论失败 rc={got.returncode}："
                      f"{(got.stderr or got.stdout or '').strip()[:400]}")


def _send_frame(record: dict, sid: str, args, body: str) -> None:
    """Deliver the frame. ``--dry-run`` prints the command and stops."""
    cmd = [sys.executable, "-m", "super_agent.dispatch_cli", "--session", sid,
           "--detach", "--no-activate", "--timeout", str(args.timeout),
           "--task", body]
    if args.dry_run:
        print("[dry-run] " + " ".join(cmd[:-1]) + " --task <正文>")
        return
    got = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
    if got.returncode != 0:
        raise Refused(f"投递失败 rc={got.returncode}："
                      f"{(got.stderr or got.stdout or '').strip()[:400]}")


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
    cmd = [sys.executable, "-m", "super_agent.console", "archive", sid]
    got = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if got.returncode != 0:
        raise Refused(f"归档失败 rc={got.returncode}："
                      f"{(got.stderr or got.stdout or '').strip()[:300]}")


# ------------------------------------------------------------------ helpers
def _load_record(args) -> tuple[dict, Path]:
    if not args.project or not args.issue or not args.role:
        raise Refused("这一步需要 --project / --issue / --role（与 start 时相同）")
    path = state.state_path(_runtime_root(), args.project, args.issue, args.role)
    return state.load(path), path


def _thread_key(record: dict, table) -> str:
    entry = table.project(record["project"]) or {}
    repo = str(entry.get("repo") or "")
    if not repo:
        raise Refused(f"项目 {record['project']} 在 allowlist 里没有 repo")
    from super_agent import issuekey
    return issuekey.thread_key(repo, record["issue"])


def _bound_sessions(thread: str) -> dict:
    """``role -> (sid, name)`` for one thread; ``{}`` when nothing is bound."""
    issues = session_ledger.load_issue_sessions(_cfg())
    entry = issues.get(thread)
    if not isinstance(entry, dict):
        return {}
    out = {}
    for role, rec in entry.items():
        if isinstance(rec, dict) and rec.get("session"):
            out[str(role)] = (str(rec["session"]), str(rec.get("name") or ""))
    return out


def _previous_binding(thread: str, role: str) -> str:
    issues = session_ledger.load_issue_sessions(_cfg())
    entry = issues.get(thread)
    if entry is None:
        return "上一绑定：无（该单从未绑定，本次首次）"
    if not isinstance(entry, dict):
        return f"上一绑定：无（记录类型 {type(entry).__name__}）"
    rec = entry.get(role)
    if not isinstance(rec, dict) or not rec.get("session"):
        return f"上一绑定：{role} 无"
    return f"上一绑定：{role} = {str(rec['session'])[:16]}…（本次覆盖）"


# --------------------------------------------------------------------- entry
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="pm_dispatch",
        description="PM 派单四步：start → check → bind → dispatch（每步可 back）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--project", help="allowlist 里的项目名")
        p.add_argument("--issue", type=int, help="单号")
        p.add_argument("--role", help=f"角色：{'/'.join(BINDABLE)}")
        p.add_argument("--allowlist", help="allowlist 路径（默认读 agent_config）")
        p.add_argument("--dry-run", action="store_true", help="只打印，不动外部世界")

    p = sub.add_parser("start", help="步骤 1：选项目/单号/角色，显示本单现状")
    common(p)
    p.add_argument("--list", action="store_true", help="只列 allowlist 里的项目")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("check", help="步骤 2：查绑定 + ctx 门禁，给四种结论")
    common(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("bind", help="步骤 3：建会话或接手已起的会话，登记绑定")
    common(p)
    p.add_argument("--session", default="", help="已存在的 sid（必须配 --activated）")
    p.add_argument("--activated", action="store_true",
                   help="确认你看到过 `[dispatch] activated (` 这一行")
    p.add_argument("--create", action="store_true", help="让本工具建会话并等 warm-up")
    p.add_argument("--name", default="", help="新会话键名（默认 角色-项目-单号）")
    p.add_argument("--cwd", default="", help="建会话的目录（默认按角色取真源）")
    p.add_argument("--timeout", type=int, default=300, help="等 activated 的上限秒数")
    p.set_defaults(func=cmd_bind)

    p = sub.add_parser("dispatch", help="步骤 4：发短令评论 + 投递帧")
    common(p)
    p.add_argument("--body-file", help="短令正文文件")
    p.add_argument("--post-comment", action="store_true", help="同时发 Issue 评论")
    p.add_argument("--timeout", type=int, default=300)
    p.set_defaults(func=cmd_dispatch)

    p = sub.add_parser("back", help="回退：只归档不删除，帧收不回会明说")
    common(p)
    p.add_argument("--to", required=True, help=f"目标步骤：{'/'.join(state.STEPS)}")
    p.set_defaults(func=cmd_back)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Refused as exc:
        print(f"[拒绝] {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except state.StateError as exc:
        print(f"[状态错] {exc}", file=sys.stderr)
        return EXIT_BAD_STATE


if __name__ == "__main__":
    raise SystemExit(main())
