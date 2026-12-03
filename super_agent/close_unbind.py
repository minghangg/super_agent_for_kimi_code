"""Ending the role bindings of a closed Issue (#196).

Why this module exists
----------------------
``issue_sessions.json`` had writers but no per-role delete: ``bind_role`` wrote,
``close_thread`` dropped the whole thread, and nothing ended one role. So
closing an Issue archived its sessions and left every row behind, the close
condition ``binding_cleared`` could never become true, and each round wrote
another ``close_reconcile.blocked``. Measured 2026-12-03: seven threads, ``#175``
at 606 attempts, all naming ``binding still registered``.

Two callers need the same ending - ``issue_cli close`` when an Issue closes, and
``cli closeout`` for a ledger that predates the fix - so it lives here once.
The write itself stays in :mod:`super_agent.session_broker`, under the map lock.

A PM binding is never ended here: one PM covers every issue, so its claim is a
standing appointment rather than this thread's. That rule lives in
``session_broker.KEPT_ROLES``, and this module does not restate it - a second
copy is a second answer.
"""
from __future__ import annotations

import sys

from . import session_broker


def roles_to_unbind(entry: dict) -> list[str]:
    """The roles of one thread record that may leave with the issue."""
    if not isinstance(entry, dict):
        return []
    return sorted(role for role in entry
                  if role not in session_broker.KEPT_ROLES)


def unbind_thread(thread: str, cfg: dict | None = None) -> list[str]:
    """End every retireable role of ``thread``; returns the roles removed.

    A thread with nothing to remove answers ``[]`` rather than raising: "already
    clear" is the normal state for a second run, and turning it into an error
    would make an idempotent command fail on its second use.
    """
    entry = session_broker.read_issue_sessions(cfg).get(thread)
    roles = roles_to_unbind(entry)
    if not roles:
        return []
    result = session_broker.unbind_role(thread, roles, cfg=cfg)
    return sorted((result or {}).get("removed") or {})


def unbind_roles(thread: str, roles, cfg: dict | None = None) -> dict:
    """End exactly ``roles`` of ``thread``; returns ``{role: record}`` removed.

    The close path knows which roles it archived and which it must keep, so it
    names them; :func:`unbind_thread` is the "everything retireable" form the
    one-time cleanup uses. Both go through the same broker write.
    """
    wanted = [role for role in (roles or ())
              if role not in session_broker.KEPT_ROLES]
    if not wanted:
        return {}
    result = session_broker.unbind_role(thread, wanted, cfg=cfg)
    return (result or {}).get("removed") or {}


def unbind_after_close(found, kept: dict, cfg: dict | None = None) -> list:
    """Unbind the roles a close retired; ``[(thread, role, record), ...]``.

    ``found`` is the ``[(thread, record)]`` list ``issue_cli close`` read before
    archiving, and ``kept`` names the roles that must stay: no session to
    archive, a long-lived key, a failed archive, or no archive command
    configured. The registration is the only record that such a session still
    holds the thread.

    A thread that cannot be unbound is reported and skipped rather than raised:
    the archive already happened and cannot be undone, so refusing here would
    leave the map and the archive disagreeing about which one succeeded.
    """
    out: list = []
    for thread, record in found:
        roles = [role for role in (record or {})
                 if role not in kept.get(thread, [])]
        try:
            removed = unbind_roles(thread, roles, cfg=cfg)
        except (session_broker.BrokerError, OSError) as exc:
            print(f"[警告] 未解绑 {thread} {roles}：{exc}", file=sys.stderr)
            continue
        out.extend((thread, role, removed[role]) for role in sorted(removed))
    return out


def unbind_one(thread: str, role: str, cfg: dict | None = None) -> list[str]:
    """End one named role of one thread; returns what was removed.

    The ``back`` step's form: it knows the thread and the single role its record
    names. A ``pm`` claim is never this step's to end, so it answers ``[]``
    instead of letting the broker refuse - a refusal there would print a warning
    for a correct outcome.
    """
    if role in session_broker.KEPT_ROLES:
        return []
    try:
        return sorted(unbind_roles(thread, [role], cfg=cfg))
    except (session_broker.BrokerError, OSError) as exc:
        print(f"  [警告] 未解绑 {thread} {role}：{exc}", file=sys.stderr)
        return []
