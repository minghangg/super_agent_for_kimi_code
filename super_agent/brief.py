"""Short-form recovery brief, and the single-issue context card.

``brief`` answers one question: can a fresh session resume from this page
alone? It is a *pointer* document on purpose. It names the paths, session ids,
action ids and comment ids the next session needs, and it never copies prose:
that is what keeps it inside the line/byte caps and what keeps a 2000-character
comment from landing in a transcript.

Six sections, fixed order, always printed. An empty section prints its empty
state instead of disappearing, because a missing section is indistinguishable
from "nothing to do" once the output is a screenshot in a handoff.

1. role/authorisation entry points (paths only)
2. projects and their PM session ids (keys and ids only)
3. items waiting on the supervisor (outbox ``waiting_person``/``uncertain``,
   index ``needs_person``)
4. items waiting on the user (the same sources, marked as a user question)
5. recent cross-project decisions (issue number and comment id only)
6. system health (``health.json``, cross-checked against ``index.json``)

Over budget, items are dropped lowest priority first (user, then
supervisor, then release/urgent, then normal) and every drop becomes a
``还有 N 项；取回：<command>`` line whose command really does fetch the items
back (``brief --full``). Silently dropping an item is the one behaviour this
module does not have.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import brief_contract as _contract
from . import timefmt

PRIORITY_SKELETON = _contract.PRIORITY_SKELETON
PRIORITY_USER = _contract.PRIORITY_USER
PRIORITY_DECISION = _contract.PRIORITY_DECISION
PRIORITY_URGENT = _contract.PRIORITY_URGENT
PRIORITY_NORMAL = _contract.PRIORITY_NORMAL

SECTIONS = (
    ("role", "1. 角色/授权恢复入口"),
    ("projects", "2. 当前项目及 PM 引用"),
    ("decision", "3. 等 supervisor 裁决的事项"),
    ("user", "4. 等用户的事项"),
    ("decisions", "5. 最近跨项目决定的引用"),
    ("health", "6. 系统健康"),
)

USER_MARKERS = _contract.USER_MARKERS
URGENT_MARKERS = _contract.URGENT_MARKERS
_markers = _contract.markers


@dataclass(frozen=True)
class Limits:
    """Caps plus the per-section item counts that are not budget driven."""

    lines: int = 60
    bytes: int = 8 * 1024
    decisions: int = 5
    projects: int = 20
    comment_preview: int = 120


UNLIMITED = Limits(lines=10 ** 7, bytes=10 ** 9)


# The two data classes and the priority table live in
# :mod:`super_agent.brief_contract` (#147 QA round 2, P0-1): ``brief_sections``
# needs them too, and taking them from here made the two modules import each
# other. Re-exported because ``cli`` and the tests reach them by this path.
Item = _contract.Item
Problem = _contract.Problem


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


redact = _contract.redact
_clip = _contract._clip
_strict_json = _contract.strict_json
_classify = _contract._classify


def _lwa_root(cfg: dict, override: str | None) -> Path | None:
    """Workbench root: where the charter and its playbooks live.

    Two declared layers, one ordering (#147): ``--lwa`` when the operator typed
    it, then whatever :func:`super_agent.agent_config.lwa_root` resolved --
    ``$SAFKC_WORKBENCH`` first, the old key name second. That value reaches this
    ``cfg`` through ``agent_config.overrides()``, so this function reads the
    loader's answer instead of resolving a second time; the ordering, the WARN
    and the key name all stay in the one module allowed to name a private key.

    Never derived (#140): the old derivation read the session stream's parent and
    required it to be *named* ``state``, so a deployment that moved its runtime
    root to ``data`` lost its role section silently.

    A workbench root is a different fact from a runtime root - one holds
    documents, the other holds state - so it is declared once.

    ``None`` means "nobody declared one", and section 1 says so; it is not a
    prompt to look harder.
    """
    if override:
        return Path(override).expanduser().resolve()
    from . import agent_config

    engine_cfg = (cfg or {}).get("engine") or {}
    # ``workbench_root`` is the neutral name (#147); the old name is the same
    # value, still populated by ``agent_config.overrides`` so a reader that has
    # not migrated keeps working. Neither is resolved twice: the loader already
    # applied "env first, old key second".
    for key in ("workbench_root", "lwa_root"):
        declared = str(engine_cfg.get(key) or "").strip()
        if declared:
            return Path(os.path.expanduser(declared)).resolve()
    # A ``cfg`` assembled without ``overrides`` carries neither name; ask the one
    # module that owns the ordering rather than repeating it here.
    declared = agent_config.lwa_root()
    return Path(declared).resolve() if declared else None




# ------------------------------------------------------------------ sections
# The five readers live in :mod:`super_agent.brief_sections` (#147 QA P1-5):
# "what is true now" changes when a source module changes; "how it fits in 60
# lines" changes whenever a section is added. Both halves take the shared types
# from :mod:`super_agent.brief_contract`, so this import goes one way — round 2
# of the review found the two modules importing each other, which made
# ``brief_sections`` unimportable on its own.
from . import brief_sections as _sections_mod

_role_items = _sections_mod._role_items
_projects_items = _sections_mod._projects_items
_outbox_items = _sections_mod._outbox_items
_index_items = _sections_mod._index_items
_recent_decisions = _sections_mod._recent_decisions
_health_items = _sections_mod._health_items


# ------------------------------------------------------------------- render
def _compose(header: list[str], sections: dict, dropped: dict,
             retrieve: str) -> str:
    out = list(header)
    for key, title in SECTIONS:
        items = sections.get(key) or []
        out.append(title)
        if items:
            for item in items:
                out.append("  - " + item.text)
        elif not dropped.get(key):
            out.append("  无")
        if dropped.get(key):
            out.append(f"  还有 {dropped[key]} 项；取回：{retrieve}")
    return "\n".join(out) + "\n"


def _fits(text: str, limits: Limits) -> bool:
    return (text.count("\n") <= limits.lines
            and len(text.encode("utf-8")) <= limits.bytes)


def render(brief: dict, *, limits: Limits = Limits()) -> str:
    """Compose the brief, shedding the lowest-priority items until it fits.

    Skeleton items (section 1 paths, section 2 keys, section 6 health) are never
    shed: a brief without them is not a recovery brief, it is a list. When only
    skeleton items are left and the text still does not fit, the budget loses -
    printing an over-long but complete page beats printing a page that omits the
    entry points.
    """
    sections = {key: list(brief.get("sections", {}).get(key) or [])
                for key, _title in SECTIONS}
    dropped = {key: 0 for key, _title in SECTIONS}
    retrieve = brief.get("retrieve") or "python -m super_agent.cli brief --full"
    header = list(brief.get("header") or [])
    while True:
        text = _compose(header, sections, dropped, retrieve)
        if _fits(text, limits):
            return text
        worst = None
        for key, _title in SECTIONS:
            for idx, item in enumerate(sections[key]):
                if item.priority <= PRIORITY_SKELETON:
                    continue
                if worst is None or item.priority > worst[2].priority:
                    worst = (key, idx, item)
        if worst is None:
            return text
        key, idx, _item = worst
        sections[key].pop(idx)
        dropped[key] += 1


# -------------------------------------------------------------- entry point
def build_brief(cfg: dict, store, *, target: str = "supervisor",
                project: str | None = None,
                limits: Limits = Limits(),
                lwa_root: str | None = None) -> dict:
    """Collect the six sections. Read-only: nothing here writes a file."""
    root = _lwa_root(cfg, lwa_root)
    problems: list[Problem] = []

    index_path = store.index_path
    index, index_error = _strict_json(index_path)
    if index is None:
        problems.append(Problem("index.json", index_error))

    project_issues: set[int] | None = None
    if target == "pm":
        project_issues = _project_issues(cfg, project, problems)
        if project is None:
            problems.append(Problem("project", "pm brief 必须给 --project"))

    sections: dict[str, list[Item]] = {key: [] for key, _t in SECTIONS}
    sections["role"] = _role_items(root, str(cfg.get("role") or "supervisor"))

    project_items, project_problems = _projects_items(
        cfg, target=target, project=project, limit=limits.projects)
    sections["projects"] = project_items
    problems.extend(project_problems)

    outbox = _outbox_items(store, markers=_markers(cfg))
    from_index = _index_items(index, markers=_markers(cfg))
    if project_issues is not None:
        outbox = [it for it in outbox if _item_in_project(it, project_issues)]
        from_index = [it for it in from_index if _item_in_project(it, project_issues)]
    for item in outbox + from_index:
        sections[item.section].append(item)

    sections["decisions"] = _recent_decisions(
        index, project_issues=project_issues, limit=limits.decisions,
        tz=str(cfg.get("display_tz") or timefmt.DEFAULT_TZ))
    sections["health"] = _health_items(
        store, index=index, index_error=index_error,
        tz=str(cfg.get("display_tz") or timefmt.DEFAULT_TZ))

    tz = str(cfg.get("display_tz") or timefmt.DEFAULT_TZ)
    header = [f"# brief target={target}"
              + (f" project={project}" if project else "")
              + f" at={timefmt.local(_now(), tz)}",
              f"# state={store.root}  limits={limits.lines}行/{limits.bytes}B"]
    if target == "pm":
        header.append(f"# 本项目：{project or '(未指定)'}；其他项目的条目已过滤")
    for problem in problems:
        header.append(f"# WARN {problem.source}: {problem.detail}")
    return {"header": header, "sections": sections, "problems": problems,
            "retrieve": _retrieve_command(target, project), "target": target,
            "project": project}


def _retrieve_command(target: str, project: str | None) -> str:
    cmd = f"python -m super_agent.cli brief --for {target}"
    if target == "pm" and project:
        cmd += f" --project {project}"
    return cmd + " --full"


def _item_in_project(item: Item, issues: set[int]) -> bool:
    for token in str(item.text).split():
        if token.startswith("issue#"):
            try:
                return int(token[len("issue#"):]) in issues
            except ValueError:
                return False
    return False


def _project_issues(cfg: dict, project: str | None,
                    problems: list[Problem]) -> set[int]:
    """Issue numbers the allowlist binds to ``project`` (empty = nothing shown)."""
    from .allowlist import ProjectAllowlist
    path = str((cfg.get("engine") or {}).get("project_allowlist") or "").strip()
    if not project:
        return set()
    if not path:
        problems.append(Problem("allowlist", "engine.project_allowlist 未配置"))
        return set()
    try:
        data = ProjectAllowlist(path).data or {}
    except Exception as exc:  # noqa: BLE001
        problems.append(Problem("allowlist", f"{exc.__class__.__name__}: {exc}"))
        return set()
    entry = (data.get("projects") or {}).get(project)
    if not isinstance(entry, dict):
        problems.append(Problem("allowlist", f"项目 {project!r} 未登记"))
        return set()
    return {int(n) for n in (entry.get("issues") or [])}


# ------------------------------------------------------------------ context
def parse_issue_ref(text: str, default_repo: str = "") -> tuple[str, int]:
    """``owner/name#12``, ``#12`` or ``12`` -> ``(repo, 12)``."""
    raw = str(text or "").strip()
    if "#" in raw:
        repo, _, number = raw.partition("#")
        repo = repo.strip() or default_repo
    else:
        repo, number = default_repo, raw
    number = number.strip()
    if not number.isdigit():
        raise ValueError(f"issue 引用里没有编号: {text!r}")
    if not repo or repo.count("/") != 1:
        raise ValueError("issue 引用需要 repo（owner/name），配置里也没有 github.repo")
    return repo, int(number)


def build_context(source, ref: str, *, default_repo: str = "",
                  limits: Limits = Limits(), max_comments: int = 8) -> dict:
    """One issue card: goal, last decision, acceptance, comment ids.

    Comment bodies are never returned in full: every one becomes a single
    collapsed line clipped to ``limits.comment_preview`` characters.
    """
    repo, number = parse_issue_ref(ref, default_repo)
    title = source.title(number)
    comments = source.comments(number)
    preview = limits.comment_preview
    tail = comments[-max_comments:]
    last = comments[-1] if comments else None
    acceptance = []
    for comment in reversed(comments):
        for line in str(comment.get("body") or "").splitlines():
            if not ("验收" in line or "acceptance" in line.lower()):
                continue
            text = _clip(line, preview)
            if text and text not in acceptance:
                acceptance.append(text)
            if len(acceptance) >= 3:
                break
        if len(acceptance) >= 3:
            break
    return {
        "repo": repo,
        "issue": number,
        "title": _clip(title, preview),
        "last_decision": (
            {"id": last.get("id"), "summary": _clip(
                (str(last.get("body") or "").lstrip().splitlines() or [""])[0],
                preview)}
            if last else None),
        "acceptance": acceptance,
        "comments": [{"id": c.get("id"),
                      "summary": _clip(
                          (str(c.get("body") or "").lstrip().splitlines() or [""])[0],
                          preview)}
                     for c in tail],
        "total_comments": len(comments),
    }


def render_context(card: dict) -> str:
    out = [f"# context {card['repo']}#{card['issue']}",
           f"目标: {card['title'] or '(无标题)'}"]
    last = card.get("last_decision")
    out.append(f"最近决定: comment {last['id']} {last['summary']}"
               if last else "最近决定: 无（该单还没有评论）")
    if card.get("acceptance"):
        out.append("验收要求:")
        out.extend("  - " + line for line in card["acceptance"])
    else:
        out.append("验收要求: 未在评论里找到（关键字：验收／acceptance）")
    out.append(f"相关评论 id（共 {card['total_comments']} 条，取最近 "
               f"{len(card['comments'])} 条）:")
    if not card["comments"]:
        out.append("  无")
    for row in card["comments"]:
        out.append(f"  - {row['id']} {row['summary']}")
    return "\n".join(out) + "\n"
