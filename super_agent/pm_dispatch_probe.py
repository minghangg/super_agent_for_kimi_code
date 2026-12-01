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

from super_agent import agent_config, issue_prefix, issuekey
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


def github_only_projects(known: list) -> tuple[list, str]:
    """``(names, problem)`` -- projects GitHub knows that the allowlist does not.

    Reported, not listed as choices: a dispatch goes through the allowlist, so
    offering one of these would promise something the gate refuses. Both tables
    are deployment data; neither is copied into code (hard constraint 2).

    ``problem`` is the third answer (QA 7309923077 P1-4): an unreadable table is
    **not** "no extra projects". Returning ``[]`` for both made a corrupt
    ``gh_projects.json`` indistinguishable from a table that genuinely holds
    nothing extra, which is exactly the "cannot tell absent from broken" shape
    ``fail_loud.md`` §2.3 forbids. The caller decides how loud to be; it is told.
    """
    table = agent_config.projects()
    if not table:
        raw = agent_config.projects_file()
        if not raw:
            return [], ""
        path = Path(raw)
        if not path.is_file():
            return [], f"GitHub 项目表不存在：{path}"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [], f"GitHub 项目表读不出：{path}（{type(exc).__name__}: {exc}）"
        projects = data.get("projects") if isinstance(data, dict) else None
        if not isinstance(projects, dict):
            return [], f"GitHub 项目表格式不对：{path} 需要 {{\"projects\": {{...}}}}"
        table = {str(k).lower(): str(v) for k, v in projects.items()}
    seen = {str(name) for name in known}
    return sorted(str(name) for name in table if str(name) not in seen), ""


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

    The sentence is **not written here** (QA 7309923077 P2-6): ``issue_prefix``
    already phrased this three-state answer, and two copies drifted within one
    round -- one carried the ``bound`` timestamp, the other a record-type branch.
    This forwards, so there is one sentence and one place to change it. The
    reading stays here because the caller may have the map already in hand.
    """
    if issues is None:
        from super_agent import session_ledger
        issues = session_ledger.load_issue_sessions()
    return issue_prefix.previous_binding(thread, role, issues)


def verdict(role: str, bound: dict, gate: dict | None, gate_error: str = "") -> dict:
    """``{"verdict", "reason", "gate"}`` -- the four words, decided in one place.

    Takes the gate's answer rather than fetching it, so the four branches can be
    tested without a server; the caller fetches.

    ``gate`` carries the verdict itself, on every branch (QA 7309923077 P0-2).
    It used to be ``{}`` when the gate could not answer, so the word existed
    only in the printed reason and the next step had nothing to read -- a
    conclusion with no executor is a comment, not a gate.
    """
    sid, _name = bound.get(role, ("", ""))
    if not sid:
        return {"verdict": "create", "reason": "该单没有这一角色的绑定",
                "gate": {"verdict": "create", "code": 0, "msg": "", "kind": ""}}
    if gate_error:
        return {"verdict": "blocked", "reason": f"门禁答不出（{gate_error}）；"
                                               f"已有一个绑定，先人工确认它是不是活的",
                "gate": {"verdict": "blocked", "code": None, "msg": gate_error,
                         "kind": ""}}
    recorded = {"verdict": (gate or {}).get("verdict"), "code": (gate or {}).get("code"),
                "msg": (gate or {}).get("msg"), "kind": (gate or {}).get("kind")}
    if (gate or {}).get("code") == 0:
        return {"verdict": "reuse", "gate": recorded,
                "reason": f"复用：{recorded['kind']} ctx 放行（{recorded['msg']}）"}
    return {"verdict": "refuse", "gate": recorded,
            "reason": f"阻断：{recorded['msg']}（rc={recorded['code']}）"}


def binding_blocker(record: dict) -> str:
    """Why ``bind`` may not proceed from this record, or ``""``.

    ``check`` decides; this is what makes the decision **binding** (QA
    7309923077 P0-2). Without it ``blocked`` and ``refuse`` were prose: ``bind``
    only looked at ``record["step"]``, so a scheduler could create a second
    session over a live binding while the previous step had just said not to.

    The rule differs by verdict, and the difference matters:

    * ``create`` -- nothing is bound; a new session is the only way forward;
    * ``reuse`` -- a live binding the gate allows; bind it as-is (``--create``
      would leave two);
    * ``blocked`` -- the gate could not answer. Refuse, because the position is
      occupied: archive it first (``back``) or confirm by hand, then re-``check``;
    * ``refuse`` -- the gate said no. Same refusal, different sentence: the
      session is alive but cannot take more work.
    """
    verdict_word = str(((record.get("gate") or {}).get("verdict")) or "")
    # ``refuse`` covers the labelled forms too (``refuse-35``, ``refuse-60``):
    # the gate names the line it applied, and the prefix is what it has in common.
    occupied = verdict_word == "blocked" or verdict_word.startswith("refuse")
    if occupied:
        held = str(record.get("session") or "")
        tail = f"（当前绑定 {held[:16]}…）" if held else ""
        return (f"check 的结论是 {verdict_word}{tail}：该位置已被占用。"
                f"先 back 到 checked 并归档旧会话，或人工确认后重跑 check")
    return ""


def ask_gate(sid: str) -> tuple[dict, str]:
    """``(answer, error)``. A gate failure is returned, never raised here.

    The caller decides what an unanswerable gate means for its step; this module
    only reports that it could not answer.
    """
    try:
        return ops.ctx_gate(sid), ""
    except ops.OpFailed as exc:
        return {}, str(exc)


def deployment_root(runtime_root=None, checkout=None) -> Path:
    """The workbench root, from the one resolver that owns it.

    ``agent_config.root()`` answers the neutral name (``engine.workbench_root``,
    ``$SAFKC_WORKBENCH``) and falls back to the retired spelling only when a
    deployment still writes it -- so this asks once instead of re-deriving an
    order that ``workbench_root_declared`` already owns.

    When nothing is declared the runtime root is asked for evidence
    (``infer_from_runtime`` needs a real ``events.jsonl`` and a workbench
    marker). No evidence, no answer: this raises rather than returning the
    process's working directory, because that fallback is the failure being
    fixed (QA 7309923077 P1-5).
    """
    from super_agent import workbench_root
    try:
        declared, _source = agent_config.root()
    except workbench_root.WorkbenchRootMissing:
        declared = None
    if declared is not None:
        return Path(declared).resolve()
    inferred = workbench_root.infer_from_runtime(runtime_root, checkout=checkout)
    if inferred is None:
        raise LookupError(
            "无法确定工作台根：allowlist 的 cwd 是相对路径，需要按部署根解析。"
            "请配 $SAFKC_WORKBENCH 或 agent.json 的 workbench 根，"
            "不要把相对 cwd 按调用方当前目录解析")
    return inferred


def absolute_cwd(raw: str, runtime_root=None, checkout=None) -> str:
    """An absolute ``cwd``; a relative one is anchored at the deployment root.

    Anchoring is not a convenience: a relative value in a tracked allowlist
    describes the deployment's layout, and resolving it against the caller's
    directory makes one entry name two directories. ``dispatch_cli`` calls
    ``os.path.abspath`` on what it is given, so passing ``"."`` through would put
    the session wherever the PM happened to run from -- measured as the exact
    accident the Issue's addendum records.
    """
    path = Path(str(raw or "")).expanduser()
    if not str(raw or "").strip():
        raise LookupError("cwd 是空值：allowlist 的条目必须声明目录")
    if path.is_absolute():
        return str(path)
    return str((deployment_root(runtime_root, checkout) / path).resolve())


def worker_cwd(table, project: str, runtime_root=None, checkout=None) -> str:
    """The project's ``cwd`` as an absolute directory, or a refusal.

    One function for both readers (``--list`` display and session creation), so
    what the PM is shown is what the session gets.
    """
    raw = str(entry_of(table, project).get("cwd") or "")
    if not raw:
        raise LookupError(f"项目 {project} 在 allowlist 里没有 cwd")
    return absolute_cwd(raw, runtime_root, checkout)


def list_rows(table, runtime_root=None, checkout=None) -> list[str]:
    """One tab-separated line per project, with the **resolved** cwd.

    Shows the answer rather than the declaration (QA 7309923077 P1-5):
    printing ``cwd=.`` tells a PM nothing, and the whole point of the addendum
    is that the three directories are visible before a session lands in the
    wrong one. A cwd that cannot be resolved is reported in place, not hidden.
    """
    rows = []
    for name in project_names(table):
        entry = entry_of(table, name)
        raw = str(entry.get("cwd", ""))
        if not raw:
            resolved = "(未声明)"
        else:
            try:
                resolved = absolute_cwd(raw, runtime_root, checkout)
            except LookupError as exc:
                resolved = f"(解析不出：{exc})"
        rows.append(f"{name}\t{entry.get('repo', '')}\t{raw}"
                    f"\t→ {resolved}\tmode={entry.get('mode', '')}")
    return rows
