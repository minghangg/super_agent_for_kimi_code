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
    # One reader of the project tables (#185 r5, QA 7340159831 P2-1): the CLI's
    # own resolver, which knows the **full** fallback chain -- inline -> declared
    # file -> ``$SAFKC_PROJECTS_FILE`` -> ``<checkout>/config/gh_projects.json``.
    # The local copy used to stop after the declared file, so on a real
    # deployment it answered "no extra projects" for a table that was right
    # there -- exactly the absent/broken confusion this function's docstring
    # promises not to make.
    from super_agent import issue_cli
    try:
        table = issue_cli._load_projects(None)
    except Exception as exc:      # noqa: BLE001  its refusal is this function's answer
        return [], f"GitHub 项目表读不出：{type(exc).__name__}: {exc}"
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

    ``gate`` carries the decision at **two** levels, on every branch (QA
    7309923077 P0-2 wrote the first, QA 7311121399 the second): ``label`` is
    this module's four-word answer, and ``verdict`` is what
    :mod:`super_agent.ctx_gate` said in its own vocabulary (``allow``,
    ``warn``, ``hard-cap``), kept because naming the threshold that fired is
    useful in the sentence. Only the label has an executor: ``ctx_gate`` never
    says ``reuse``, so a branch that reads its word cannot match, which is how
    ``--create`` came to overwrite a live binding.
    """
    sid, _name = bound.get(role, ("", ""))
    if not sid:
        return {"verdict": "create", "reason": "该单没有这一角色的绑定",
                "gate": {"label": "create", "verdict": "create", "code": 0,
                         "msg": "", "kind": ""}}
    if gate_error:
        return {"verdict": "blocked", "reason": f"门禁答不出（{gate_error}）；"
                                               f"已有一个绑定，先人工确认它是不是活的",
                "gate": {"label": "blocked", "verdict": "blocked", "code": None,
                         "msg": gate_error,
                         "kind": ""}}
    recorded = {"verdict": (gate or {}).get("verdict"), "code": (gate or {}).get("code"),
                "msg": (gate or {}).get("msg"), "kind": (gate or {}).get("kind")}
    if (gate or {}).get("code") == 0:
        return {"verdict": "reuse", "gate": {**recorded, "label": "reuse"},
                "reason": f"复用：{recorded['kind']} ctx 放行（{recorded['msg']}）"}
    return {"verdict": "refuse", "gate": {**recorded, "label": "refuse"},
            "reason": f"阻断：{recorded['msg']}（rc={recorded['code']}）"}


#: ``ctx_gate.verdict()``'s words that mean "this session may take more work".
ALLOWING_GATE_WORDS = frozenset({"allow", "allow-unknown", "warn", "force-allow"})


def gate_label(record: dict) -> str:
    """The four-word conclusion ``check`` reached, as ``bind`` has to read it.

    ``create`` / ``reuse`` / ``refuse`` / ``blocked`` -- the **label**, never the
    gate's own vocabulary. "May this bind proceed" is a question about the
    decision, so the decision is what gets read (SR r4, cid 7311179705).

    Records written before the label existed carry only the gate's word; they
    are normalised rather than left to match nothing. ``hard-cap`` refuses by
    conclusion, not by spelling -- it has no ``refuse`` prefix and is the one
    answer that clears no ``--force``, so ``startswith("refuse")`` used to let
    it through. A word this function cannot place returns ``blocked``: **fail
    closed**, since an unreadable conclusion that reads as "go ahead" is the
    failure this gate exists to stop (``fail_loud.md`` §2.3).
    """
    gate = record.get("gate") or {}
    label = str(gate.get("label") or "")
    if label:
        return label
    word = str(gate.get("verdict") or "")
    held = str(record.get("session") or "")
    if word == "blocked":
        return "blocked"
    if word == "create" or not held:
        return "create"
    if word == "hard-cap" or word.startswith("refuse"):
        return "refuse"
    if word in ALLOWING_GATE_WORDS:
        return "reuse"
    return "blocked"


def binding_blocker(record: dict, creating: bool | None = None) -> str:
    """Why ``bind`` may not proceed from this record, or ``""``.

    ``check`` decides; this is what makes the decision **binding** (QA
    7309923077 P0-2). Without it ``blocked`` and ``refuse`` were prose: ``bind``
    only looked at ``record["step"]``, so a scheduler could create a second
    session over a live binding while the previous step had just said not to.

    ``creating`` is the second dimension (SR r3, cid 7310618752): the verdict
    alone does not say what ``bind`` is about to do. ``reuse`` means the live
    binding is the one to use -- binding it is right, **creating** over it leaves
    two workers on one position, which is the failure this gate exists for.
    ``None`` means "not asking about the action", which keeps the verdict-only
    question answerable for callers that only have the record. Branches read
    :func:`gate_label`, never the gate's own word (QA 7311121399 P0-2); the
    word is quoted in the sentence when there is one, because it names the
    threshold that fired.
    """
    label = gate_label(record)
    word = str(((record.get("gate") or {}).get("verdict")) or "")
    shown = word or label
    held = str(record.get("session") or "")
    tail = f"（当前绑定 {held[:16]}…）" if held else ""
    if label == "blocked":
        return (f"check 的结论是 blocked{tail}：门禁没答上来，位置可能已被占用。"
                f"先人工确认该会话是不是活的；要重新判定直接再跑 check"
                f"（check 可重复执行）。要放弃本单记录用 back --to created"
                f"（back 只能往回走，--to checked 在 checked 状态下非法）")
    if label == "refuse":
        return (f"check 的结论是 {shown}{tail}：该会话已到上限，不能接新活。"
                f"要重新判定直接再跑 check（例如上限已回落，check 可重复执行）。"
                f"要换会话就先 back --to created 撤销本单记录，再重新 start"
                f"（back 只能往回走，--to checked 在 checked 状态下非法）")
    if label == "reuse" and creating:
        return (f"check 的结论是 reuse{tail}：该位置已有可用会话，**不要新建**。"
                f"复用请直接 --session <sid> --activated（去掉 --create）")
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


class RelativeCwd(LookupError):
    """A project's ``cwd`` is not absolute. **Never resolved**, only refused.

    SR ruling r3 (cid 7310618752): ``allowlist.json`` 的项目 ``cwd`` 必须是绝对
    路径。Every candidate runner-up -- the deployment root, its parent, a
    checkout guessed from the repo name -- is a guess, and a guess is how the
    same entry came to name two directories in two rounds. This is the same
    principle ``agent.session_root`` already follows: unset means refuse, never
    infer.

    ``LookupError`` because the callers already handle "this declaration cannot
    be used" as one refusal with one exit code; a second exception type would
    give one missing fact two identities.
    """


def absolute_cwd(raw: str, project: str = "") -> str:
    """The declared ``cwd``, or a refusal naming the project and the value.

    Absolute passes through. Relative raises :class:`RelativeCwd` with the
    project, the field and the value, plus the fix -- because the reader has to
    be able to edit the file without going to look up what shape was expected.
    """
    text = str(raw or "").strip()
    label = f"项目 {project!r} 的 allowlist cwd" if project else "allowlist cwd"
    if not text:
        raise LookupError(f"{label} 是空值：必须声明一个绝对目录")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise RelativeCwd(
            f"{label} 不是绝对路径：{text!r}。allowlist 的 cwd 必须是绝对路径"
            f"（SR 裁定：不解析、不锚定任何基准目录）。请把它改成绝对路径，"
            f"例如 <该项目的检出根>")
    return str(path)


def worker_cwd(table, project: str) -> str:
    """The project's ``cwd`` as an absolute directory, or a refusal.

    **One function for both readers** -- ``start``'s summary and ``--list``'s
    display use the same call, so what the PM is shown is what the session gets
    (SR r3: ``tools/pm_dispatch.py:131`` must agree with ``--list``).
    """
    return absolute_cwd(str(entry_of(table, project).get("cwd") or ""), project)


def list_rows(table) -> list[str]:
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
                resolved = absolute_cwd(raw, name)
            except LookupError as exc:
                resolved = f"(不可用：{exc})"
        rows.append(f"{name}\t{entry.get('repo', '')}\t{raw}"
                    f"\t→ {resolved}\tmode={entry.get('mode', '')}")
    return rows


def cwd_note(table, project: str) -> str:
    """The ``cwd`` cell for a human: the absolute directory, or why there is none.

    Display only -- it never forwards a value to the dispatcher. The refusal
    sentence is included rather than swallowed, so ``start`` shows the same fact
    ``bind --create`` would refuse on instead of printing a path that would not
    be used.
    """
    try:
        return worker_cwd(table, project)
    except LookupError as exc:
        return f"不可用（{exc}）"
