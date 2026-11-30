"""The role → action matrix for the configuration page (#151 A2).

Why this module exists
----------------------
A2 asks 「哪个角色能建单／关单／评论／派单」, and the answer already exists as
:func:`super_agent.issue_cli._policy` — the table ``--do`` is checked against.
The first version of the page printed :data:`super_agent.markers.NOTIFY_ACTIONS`
for every role, so all ten rows were identical and the matrix answered nothing
(QA P1-4).

It is a module of its own because it is a different subject from "read this
file": it reads **code** (the policy) and a deployment's role table, and it is
the one display here whose correctness is a security claim. Nothing here writes.
"""
from __future__ import annotations

from . import role_config


def permissions(table=None) -> dict:
    """Which role may do which privileged action, from the one policy.

    ``table`` is the effective :class:`role_config.RoleConfig`; ``None`` loads it
    the way the CLI does, so the page shows the deployment's own role names.
    """
    from . import issue_cli

    effective = table or role_config.load()
    policy = issue_cli._policy(effective)              # the gate ``--do`` checks
    actions = sorted(policy)
    rows = []
    for symbol in role_config.BUILTIN_ROLES:
        allowed = [action for action in actions if symbol in policy[action]]
        rows.append({
            "role": symbol,
            "prefix": effective.prefix(symbol),
            "delivery_prefix": effective.delivery_prefix(symbol),
            "actions": allowed,
        })
    return {"ok": True, "rows": rows, "actions": actions,
            "source": "issue_cli._policy（--do 实际检查的那张表）",
            "note": "只读矩阵：谁用哪个前缀、能执行哪些动作；改权限另立单"}


__all__ = ["permissions"]
