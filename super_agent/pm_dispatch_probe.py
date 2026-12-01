"""What a PM needs to know before scheduling: projects, bindings, and a verdict.

Why this module exists (#166)
-----------------------------
:mod:`tools.pm_dispatch` walks four steps and prints what it found. Finding is a
different job: read the allowlist, turn a project into a thread key, look up what
is already bound, and turn the gate's answer into one of four words. Those are
pure reads (plus one subprocess call that is injected), and keeping them in the
shell made the shell the place where every question about "what is the state of
this issue" had to be answered inline.

Nothing here writes. The one side effect is calling the gate, and that is done
through :mod:`super_agent.pm_dispatch_ops` so this module stays testable without
a server.

The four verdicts, and why they are four
----------------------------------------
``reuse`` -- something is bound and the gate lets it take more work.
``create`` -- nothing is bound, so a new session is the only way forward.
``refuse`` -- something is bound and the gate says no; creating a replacement
would leave the old one bound and unarchived.
``blocked`` -- the gate could not answer. **Never downgraded to ``create``**: a
binding exists, and two workers on one position is a worse failure than waiting.
"""
from __future__ import annotations

import json
from pathlib import Path

from super_agent import agent_config, issuekey
from super_agent import allowlist as allowlist_mod
from super_agent import pm_dispatch_ops as ops


def load_allowlist(path: str | None = None, checkout: Path | None = None) -> allowlist_mod.ProjectAllowlist:
    """The project table. An unusable file is an error, not an empty table."""
    raw = (path or "").strip() or agent_config.allowlist_file()
    if not raw:
        root = checkout or Path(__file__).resolve().parents[1]
        raw = str(root / "config" / "allowlist.json")
    table = allowlist_mod.load(raw)
    if table.data is None:
        raise LookupError(f"allowlist 不可用：{table.load_error or table.path}")
    return table


def project_names(table: allowlist_mod.ProjectAllowlist) -> list[str]:
    return sorted((table.data or {}).get("projects", {}))


def entry_of(table: allowlist_mod.ProjectAllowlist, project: str) -> dict:
    return table.project(project) or {}


def github_only_projects(known: list) -> list:
    """Projects the GitHub table knows and the allowlist does not.

    Reported, not listed as choices: a dispatch goes through the allowlist, so
    offering one of these would promise something the gate refuses. Both tables
    are deployment data; neither is copied into code (hard constraint 2).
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
    seen = {str(name) for name in known}
    return sorted(str(name) for name in table if str(name) not in seen)


def thread_key(table: allowlist_mod.ProjectAllowlist, project: str, issue) -> str:
    """``owner/repo#N`` for this project, refusing a project without a repo."""
    repo = str(entry_of(table, project).get("repo") or "")
    if not repo:
        raise LookupError(f"项目 {project} 在 allowlist 里没有 repo")
    return issuekey.thread_key(repo, issue)


def bound_sessions(thread: str, issues: dict | None = None) -> dict:
    """``role -> (sid, name)`` for one thread; ``{}`` when nothing is bound."""
    if issues is None:
        from super_agent import session_ledger
        issues = session_ledger.load_issue_sessions()
    entry = issues.get(thread)
    if not isinstance(entry, dict):
        return {}
    out = {}
    for role, rec in entry.items():
        if isinstance(rec, dict) and rec.get("session"):
            out[str(role)] = (str(rec["session"]), str(rec.get("name") or ""))
    return out


def describe_previous(thread: str, role: str, issues: dict | None = None) -> str:
    """One line: what this position held, distinguishing absent from ``null``.

    ``bind_role`` overwrites the entry, so without reading it first a rebind
    silently replaces the record the scheduler reads -- and "was this ever bound"
    is exactly the question the next run asks.
    """
    if issues is None:
        from super_agent import session_ledger
        issues = session_ledger.load_issue_sessions()
    if thread not in issues:
        return "上一绑定：无（该单从未绑定，本次首次）"
    entry = issues.get(thread)
    if entry is None:
        return "上一绑定：无（该单在 issue_sessions.json 里是 null，本次首次）"
    if not isinstance(entry, dict):
        return f"上一绑定：无（记录类型 {type(entry).__name__}）"
    rec = entry.get(role)
    if not isinstance(rec, dict) or not rec.get("session"):
        return f"上一绑定：{role} 无"
    return f"上一绑定：{role} = {str(rec['session'])[:16]}…（本次覆盖）"


def verdict(role: str, bound: dict, gate: dict | None, gate_error: str = "") -> dict:
    """``{"verdict", "reason", "gate"}`` -- the four words, decided in one place.

    Takes the gate's answer rather than fetching it, so the four branches can be
    tested without a server; the caller fetches.
    """
    sid, _name = bound.get(role, ("", ""))
    if not sid:
        return {"verdict": "create", "gate": {},
                "reason": "该单没有这一角色的绑定"}
    if gate_error:
        return {"verdict": "blocked", "gate": {},
                "reason": f"门禁答不出（{gate_error}）；已有一个绑定，"
                          f"先人工确认它是不是活的"}
    recorded = {"verdict": (gate or {}).get("verdict"), "code": (gate or {}).get("code"),
                "msg": (gate or {}).get("msg"), "kind": (gate or {}).get("kind")}
    if (gate or {}).get("code") == 0:
        return {"verdict": "reuse", "gate": recorded,
                "reason": f"复用：{recorded['kind']} ctx 放行（{recorded['msg']}）"}
    return {"verdict": "refuse", "gate": recorded,
            "reason": f"阻断：{recorded['msg']}（rc={recorded['code']}）"}


def ask_gate(sid: str) -> tuple[dict, str]:
    """``(answer, error)``. A gate failure is returned, never raised here.

    The caller decides what an unanswerable gate means for its step; this module
    only reports that it could not answer.
    """
    try:
        return ops.ctx_gate(sid), ""
    except ops.OpFailed as exc:
        return {}, str(exc)
