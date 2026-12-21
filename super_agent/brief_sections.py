"""The six brief sections: where each answer comes from (#147 QA P1-5).

Why this module exists
----------------------
``brief`` holds two subjects that break in different directions. *What is true
right now* — the role's documents, the project roster, the two queues, the recent
decisions, the health snapshot — is five readers over other modules' files.
*How it fits in 60 lines* is a budget problem: priority order, dropping, and the
retrieval command for every dropped item. The second is what makes ``brief`` a
*pointer* document, and it needs reading whenever somebody adds a section; the
first needs reading when a source module changes. One file made both edits look
like the same edit.

The split is a move: ``brief`` imports every name below, and re-exports the two
that were already public (``_classify``, ``_markers``), because ``cli`` and the
tests reach them through that module.

Every section returns :class:`super_agent.brief.Item` values and prints its own
empty case: a missing section is indistinguishable from "nothing to do" once the
output is a screenshot in a handoff.
"""
from __future__ import annotations

from pathlib import Path

from . import charters, health, issuekey, needs, session_events, sessionkeys, timefmt
from .brief_contract import (
    PRIORITY_NORMAL,
    PRIORITY_SKELETON,
    PRIORITY_URGENT,
    PRIORITY_USER,
    Item,
    Problem,
    _classify,
    _clip,
)
from .brief_contract import (
    strict_json as _strict_json,
)


# ------------------------------------------------------------------ sections
def _role_items(root: Path | None, role: str) -> list[Item]:
    if root is None:
        return [Item("role", PRIORITY_SKELETON,
                     "未找到工作台根目录（设 --lwa 或 $SAFKC_WORKBENCH）")]
    items = []
    # 章程不按工作台相对路径找：基线随包分发，工作台只放补充层，解析规则唯一在
    # ``charters`` 里。按 ``rules/charters/…`` 猜路径是拆仓前的写法，工作台没有
    # 这个目录时会把「章程已加载」报成「缺失」（#147 之后就错了，一直没人看见）。
    try:
        layers = charters.charter_layers(role)
    except charters.CharterMissing as exc:
        items.append(Item("role", PRIORITY_SKELETON,
                          f"章程未解析（{exc}）⇒ 先修角色名或安装完整性"))
        layers = []
    for path in layers:
        if path:
            items.append(Item("role", PRIORITY_SKELETON, path))
    for rel in ("playbooks/workflow_12steps.md",
                "playbooks/closeout_checklist.md",
                "playbooks/review_checklist.md"):
        path = root / rel
        if path.is_file():
            items.append(Item("role", PRIORITY_SKELETON, str(path)))
        else:
            items.append(Item("role", PRIORITY_SKELETON,
                              f"{path}（未找到 ⇒ 该文件缺失，先报告）"))
    return items


def _projects_items(cfg: dict, *, target: str, project: str | None,
                    limit: int) -> tuple[list[Item], list[Problem]]:
    """PM keys and sids only, read from the **configured** session root.

    One resolution source (#140): ``sessions.json`` sits beside the event
    stream, so :func:`session_events.resolve_sessions_path` answers it. The
    caller's workbench root is a document location and must not be used to
    build a state path - that is how a brief came to look for
    ``<workbench>/state/sessions.json`` in a deployment whose root is ``data``,
    and printed an empty roster instead of an error.
    """
    try:
        path = session_events.resolve_sessions_path(cfg)
    except session_events.SessionStreamNotConfigured as exc:
        return ([Item("projects", PRIORITY_SKELETON,
                      f"未知（会话根未配置：{exc}）")],
                [Problem("sessions.json", str(exc))])
    data, err = _strict_json(path)
    items: list[Item] = []
    problems: list[Problem] = []
    if data is None:
        problems.append(Problem("sessions.json", err))
        return [Item("projects", PRIORITY_SKELETON, f"未知（{err}）")], problems
    keys = sorted(k for k in data if isinstance(k, str) and k.startswith("pm-"))
    if target == "pm" and project:
        # #72：按 `sessionkeys.scoped_by` 选键，命中 `pm-<项目>` 与 `pm-<项目>-<尾>`。
        # 旧写法 `k == f"pm-{project}"` 是哑过滤——现网真实键都带随机尾 ⇒ 恒命中
        # 0 条 ⇒ 「当前项目及 PM 引用」永远打印「无」（2026-11-19 实测）。
        keys = [k for k in keys if sessionkeys.scoped_by(k, "pm", project)]
    for key in keys[:limit]:
        entry = data.get(key) or {}
        sid = str((entry or {}).get("id") or "") if isinstance(entry, dict) else ""
        items.append(Item("projects", PRIORITY_SKELETON,
                          f"{key} -> {sid or '(未记账)'}"))
    if len(keys) > limit:
        items.append(Item("projects", PRIORITY_SKELETON,
                          f"…另有 {len(keys) - limit} 个项目未列出"))
    return items, problems


def _outbox_items(store, *, markers=None) -> list[Item]:
    items: list[Item] = []
    for aid, rec in sorted(store.unfinished_outbox().items()):
        status = str(rec.get("status") or "")
        if status not in ("waiting_person", "uncertain"):
            continue
        reason = str(rec.get("reason") or "")
        payload = rec.get("payload") or {}
        awaiting = str((payload or {}).get("awaiting") or "")
        bucket = PRIORITY_USER if awaiting == "user" else _classify(reason, markers)
        issue = rec.get("issue")
        where = f"issue#{issue} " if issue is not None else ""
        section = "user" if bucket == PRIORITY_USER else "decision"
        items.append(Item(
            section, bucket,
            f"{where}{aid} ({status}) {_clip(reason, 80)}".strip() +
            "  [取回: python -m super_agent.cli status --outbox]"))
    return items


def _index_items(index: dict | None, *, markers=None) -> list[Item]:
    items: list[Item] = []
    issues = (index or {}).get("issues") or {}
    for key in sorted(issues, key=lambda k: issuekey.issue_number(k) or 0):
        rec = issues.get(key) or {}
        if not isinstance(rec, dict):
            continue
        for entry in rec.get("needs_person") or []:
            if not isinstance(entry, dict):
                continue
            # A dismissed entry is still in the index; it is only suppressed
            # here, so the audit trail (and ``status --all``) keeps it.
            if not needs.is_open(index, key, entry):
                continue
            reason = str(entry.get("reason") or "")
            bucket = _classify(reason, markers)
            section = "user" if bucket == PRIORITY_USER else "decision"
            cid = entry.get("comment_id")
            ref = f"issue#{key} comment {cid}" if cid is not None else f"issue#{key}"
            retrieve = f"python -m super_agent.cli context --issue #{key}"
            items.append(Item(section, bucket,
                              f"{ref} ({_clip(reason, 80)})  [取回: {retrieve}]"))
    return items


def _recent_decisions(index: dict | None, *, project_issues: set[int] | None,
                      limit: int, tz: str | None = None) -> list[Item]:
    if limit <= 0:
        return []
    issues = (index or {}).get("issues") or {}
    rows = []
    for key, rec in issues.items():
        if not isinstance(rec, dict):
            continue
        try:
            number = int(key)
        except (TypeError, ValueError):
            number = issuekey.issue_number(key)
            if number is None:
                continue
        if project_issues is not None and number not in project_issues:
            continue
        stamp = str(rec.get("last_event_ts") or rec.get("rebuilt_at") or "")
        rows.append((stamp, number, rec.get("last_comment_id")))
    # Sorted on the stored UTC strings: same offset for every row, so the
    # ordering is real. Only the printed form is local (#144).
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [Item("decisions", PRIORITY_NORMAL,
                 f"issue#{number} comment {cid if cid is not None else '-'} "
                 f"at {timefmt.local(stamp, tz) or '-'}")
            for stamp, number, cid in rows[:limit]]


def _health_items(store, *, index: dict | None, index_error: str,
                  tz: str | None = None) -> list[Item]:
    path = store.health_path
    if not path.is_file():
        return [Item("health", PRIORITY_SKELETON,
                     f"未知（{path.name} 不存在 ⇒ 引擎从未写过健康快照）")]
    raw, err = _strict_json(path)
    if raw is None:
        return [Item("health", PRIORITY_SKELETON, f"未知（{err}）")]
    if not raw:
        return [Item("health", PRIORITY_SKELETON,
                     f"未知（{path.name} 是空对象，没有任何字段）")]
    if index is None:
        return [Item("health", PRIORITY_SKELETON,
                     f"未知（index.json 不可读，assignments 不可信：{index_error}）")]
    snap = health.read(path)
    text = (f"pid={snap.get('pid')} mode={snap.get('mode')} "
            f"last_loop_at={timefmt.local(snap.get('last_loop_at'), tz) or '-'} "
            f"degraded={snap.get('degraded')} "
            f"last_error={_clip(snap.get('last_error'), 80) or '-'} "
            f"active_assignments={snap.get('active_assignments')}")
    items = [Item("health", PRIORITY_SKELETON, text)]
    if snap.get("degraded") or snap.get("last_error"):
        items.insert(0, Item("health", PRIORITY_URGENT, "健康状态为降级，见下一条"))
    return items

__all__ = ["_health_items", "_index_items", "_outbox_items", "_projects_items",
           "_recent_decisions", "_role_items"]
