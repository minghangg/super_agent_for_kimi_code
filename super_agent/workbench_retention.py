"""Retention numbers, the workbench document, and one precedence rule (#161).

Why this module exists
---------------------
#81 recorded a retention on every archived batch and stated, in three places,
that nothing read it (``workbench_archive_index`` module docstring, ``:26`` and
``:105``). #161 is that consumer: ``archive-scan --expired`` lists what has
outlived its window, ``archive-prune`` deletes one batch after an explicit
``--confirm``, and ``backup-prune`` trims packages by total size.

All three must answer "how long does this policy keep" the same way, so the
answer lives here. Precedence, first match wins (:func:`days_for`):

1. ``retention.<policy>`` in the workbench's own ``config/agent.json``;
2. the ``retention.days`` recorded on the batch when it was archived;
3. :data:`super_agent.workbench_archive_index.RETENTION_DAYS`.

The configured value is first because an operator editing ``retention.evidence``
is asking for a new decision about **old** batches too (判据 5: set it to 1 and
yesterday's batch appears). The recorded value is not thrown away for that
reason: a deployment that configures nothing must keep 7/30/None exactly
(判据 6), and the recorded number already *is* that number.

Validation is one definition too (:func:`problem`), called from
``config.validate`` — the engine's gate — and from each prune command, which
reads the root's document directly without the loader. A second opinion about
"what is a valid limit" is how a typo becomes a deletion.
"""
from __future__ import annotations

from pathlib import Path

from . import agent_config, workbench_archive_index

#: The private document inside a workbench root: the same file
#: :mod:`super_agent.workbench_archive` reads when it asks where the bin is.
CONFIG_REL = ("config", "agent.json")

#: The policies the archive index knows, taken from its one table.
POLICIES = tuple(workbench_archive_index.RETENTION_DAYS)

#: The only prune mode implemented. Recorded in the document so a deployment can
#: state it, refused when it names anything else: auto-deleting a backup deletes
#: the last copy of a disaster-recovery path, and #161's 边界 keeps that closed.
PRUNE_MODE = "manual_confirm"

#: ``max_total_gb`` is counted in 1024³ bytes. Stated once, because a cap that is
#: 7 % smaller than the operator worked out is a surprise at the first prune.
GB = 1024 ** 3

#: Where a day count came from. Non-empty so a listing can print it: "30 days"
#: from the built-in table and "1 day" from configuration are different facts.
SOURCE_CONFIG = "config"
SOURCE_RECORDED = "recorded"
SOURCE_BUILTIN = "builtin"

_MISSING = object()


def document(root) -> tuple[dict, str]:
    """``(doc, problem)`` for ``<root>/config/agent.json``.

    ``problem`` is non-empty when the file exists but cannot be parsed. The
    callers here decide a **deletion**, so "I could not read the limits" must
    never become "there are no limits": they refuse with the message instead.
    """
    path = Path(root).joinpath(*CONFIG_REL)
    if not path.is_file():
        return {}, ""
    try:
        return agent_config.peek(path), ""
    except agent_config.AgentConfigError as exc:
        return {}, str(exc)


def days_for(row: dict, *, doc: dict) -> tuple[int | None, str]:
    """``(days, source)`` for one index entry; ``None`` means "never expires".

    The three sources are :data:`SOURCE_CONFIG`, :data:`SOURCE_RECORDED` and
    :data:`SOURCE_BUILTIN`, in that order of precedence. ``days`` is ``None``
    when the policy is ``pinned`` or when the recorded value says so — both mean
    "keep forever", and the caller must treat that as "not a candidate" rather
    than as "expires now".
    """
    policy = policy_of(row)
    section = (doc or {}).get("retention")
    if isinstance(section, dict) and policy in section:
        value = section[policy]
        return (None if value is None else int(value)), SOURCE_CONFIG
    recorded = (row.get("retention") or {}).get("days", _MISSING)
    if isinstance(recorded, int) and not isinstance(recorded, bool):
        return recorded, SOURCE_RECORDED
    if recorded is None:
        return None, SOURCE_RECORDED
    return workbench_archive_index.RETENTION_DAYS.get(policy), SOURCE_BUILTIN


def policy_of(row: dict) -> str:
    """The policy name recorded on a batch; ``evidence`` when it names none."""
    retention = row.get("retention")
    if not isinstance(retention, dict):
        return "evidence"
    name = str(retention.get("policy") or "").strip()
    return name or "evidence"


def table(doc: dict) -> dict:
    """``policy -> days`` with the configured values laid over the shipped ones."""
    out = dict(workbench_archive_index.RETENTION_DAYS)
    section = (doc or {}).get("retention")
    if isinstance(section, dict):
        for name in out:
            if name in section:
                value = section[name]
                out[name] = None if value is None else int(value)
    return out


def backup_limits(doc: dict) -> dict:
    """``{max_total_gb, max_total_bytes, prune_mode}``; ``None`` means "no cap".

    ``max_total_bytes`` is derived here rather than at the call site: one
    multiplication, one place to be wrong about, and the caller compares ints.
    """
    section = (doc or {}).get("backup")
    section = section if isinstance(section, dict) else {}
    gb = section.get("max_total_gb")
    return {"max_total_gb": gb,
            "max_total_bytes": None if gb is None else int(float(gb) * GB),
            "prune_mode": PRUNE_MODE}


def problem(doc) -> str:
    """Why ``doc``'s ``retention``/``backup`` sections are unusable; ``""`` if fine.

    Both sections are optional: an absent one means "use the built-in numbers",
    which is every deployment that has not opted in. What is refused is a
    section that *looks* configured and cannot be honoured — a policy name
    nothing implements, a ``pinned`` with a day count (a deletable pin), a
    negative or boolean limit, a prune mode this code does not implement.
    """
    if not isinstance(doc, dict):
        return ""            # a non-object document is config.validate's finding
    retention = doc.get("retention")
    if retention is not None:
        wrong = _retention_problem(retention)
        if wrong:
            return wrong
    backup = doc.get("backup")
    if backup is not None:
        wrong = _backup_problem(backup)
        if wrong:
            return wrong
    return ""


def _retention_problem(section) -> str:
    if not isinstance(section, dict):
        return "retention 应是对象（策略名 → 天数或 null）"
    for name, days in section.items():
        if name not in POLICIES:
            return (f"retention.{name} 不是保留策略：只能是 {', '.join(POLICIES)}")
        if name == "pinned" and days is not None:
            return ("retention.pinned 只能是 null：pinned 永不删除，"
                    "给它天数等于留一条可删的口子")
        if days is not None and (isinstance(days, bool)
                                 or not isinstance(days, int) or days < 1):
            return f"retention.{name} 必须是 >= 1 的整数或 null，实际 {days!r}"
    return ""


def _backup_problem(section) -> str:
    if not isinstance(section, dict):
        return "backup 应是对象（max_total_gb / prune_mode）"
    gb = section.get("max_total_gb")
    if gb is not None and (isinstance(gb, bool)
                           or not isinstance(gb, (int, float)) or gb <= 0):
        return f"backup.max_total_gb 必须是正数或 null，实际 {gb!r}"
    mode = section.get("prune_mode", PRUNE_MODE)
    if mode != PRUNE_MODE:
        return (f"backup.prune_mode 只实现 {PRUNE_MODE!r}：自动删除备份删的是"
                f"灾难恢复的最后一份，本单不开放，实际 {mode!r}")
    return ""


__all__ = ["CONFIG_REL", "GB", "POLICIES", "PRUNE_MODE", "SOURCE_BUILTIN",
           "SOURCE_CONFIG", "SOURCE_RECORDED", "backup_limits", "days_for",
           "document", "policy_of", "problem", "table"]
