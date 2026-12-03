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


def split_command(template: str) -> list[str]:
    """Split a configured command line; a quoting error falls back to whitespace.

    Moved here from ``issue_cli`` (#196 P0-2): that module is over the size
    line, and this is a pure string helper with no dependency on it. The
    fallback is deliberate and narrow - ``shlex`` raises on an unbalanced quote,
    and refusing the whole close for a malformed deployment template would be
    worse than running the tokens the operator wrote.
    """
    import shlex
    try:
        return shlex.split(template)
    except ValueError:
        return template.split()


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


def close_roles(found, kept: dict, *, cfg: dict | None = None,
                log=None) -> list:
    """End the roles a close retired **and** record each one.

    The one call the three exit points make: the map row is the fact the
    reconciler reads, the ``session.unbound`` row is what keeps the engine's
    replay view from rebuilding the binding as a fresh assignment (#196 P1-1).
    Keeping both halves in one function is what stops a caller from doing only
    the first - which is exactly what happened before this existed.

    ``log`` is the caller's writer (``session_ledger.emit`` by default); see
    :func:`record_unbound`.
    """
    removed = unbind_after_close(found, kept, cfg=cfg)
    for thread, role, _record in removed:
        print(f"解绑 {thread} {role}（归档后契约结束）")
        record_unbound(thread, [role], cfg=cfg, log=log)
    return removed


def archive_and_close(found, *, fixed: dict, archive, cfg: dict | None = None,
                      strict: bool = False) -> dict:
    """Archive each registered session, then end the ones that succeeded.

    The whole body of a close's registration step, moved here because it is one
    responsibility - "a closing Issue's sessions leave" - and because
    ``issue_cli.py`` is over the line while this module is not (#196 P0-2).

    ``archive`` is the caller's archiver: ``True`` done, ``False`` failed,
    ``None`` no command configured. ``fixed`` is the long-lived session table
    (``{sid: name}``): those are never archived, so their registration stays.

    Returns ``{"failed": [...], "skipped": int, "strict_abort": bool}``. The
    caller decides what a strict abort means for its own exit code.
    """
    failed: list[tuple[str, str, str]] = []
    skipped = 0
    kept: dict[str, list[str]] = {}
    for key, rec in found:
        for role, item in sorted((rec or {}).items()):
            sid = str((item or {}).get("session") or "")
            if not sid:
                # Nothing to archive, but still a registered role to the
                # reconciler - and that alone keeps ``binding_cleared`` false.
                # Not added to ``kept``, so it leaves with the issue (#186's
                # worker row was exactly this shape).
                continue
            if sid in fixed:
                print(f"跳过在册固定会话 {fixed[sid]}（{role} {sid[:12]}…，不归档）")
                kept.setdefault(key, []).append(role)
                continue
            print(f"归档本单 {role}：{(item or {}).get('name') or sid[:12]}")
            done = archive(sid)
            if done is None:
                skipped += 1
                kept.setdefault(key, []).append(role)
                continue
            if not done:
                failed.append((role, sid, str((item or {}).get("name") or "")))
                kept.setdefault(key, []).append(role)
    if failed:
        print("归档失败（登记**保留**，可重试）：", file=sys.stderr)
        for role, sid, name in failed:
            print(f"  - {role} {sid}（{name or '无名字'}）", file=sys.stderr)
        return {"failed": failed, "skipped": skipped,
                "strict_abort": bool(strict)}
    if skipped:
        # No archive command configured: nothing was attempted, so the
        # registration must stay. Clearing it would lose the only record that
        # these sessions still hold the thread.
        print(f"（{skipped} 个会话未归档：归档命令未配置，登记保留）")
        return {"failed": [], "skipped": skipped, "strict_abort": False}
    close_roles(found, kept, cfg=cfg)
    return {"failed": [], "skipped": 0, "strict_abort": False}


def unbind_one(thread: str, role: str, cfg: dict | None = None,
               log=None) -> list[str]:
    """End one named role of one thread; returns what was removed.

    The ``back`` step's form: it knows the thread and the single role its record
    names. A ``pm`` claim is never this step's to end, so it answers ``[]``
    instead of letting the broker refuse - a refusal there would print a warning
    for a correct outcome.

    The ``session.unbound`` row is written for the same reason as in
    :func:`close_roles`: without it the engine's replay view keeps the session
    and re-syncs it into a fresh assignment (#196 P1-1).
    """
    if role in session_broker.KEPT_ROLES:
        return []
    try:
        removed = sorted(unbind_roles(thread, [role], cfg=cfg))
    except (session_broker.BrokerError, OSError) as exc:
        print(f"  [警告] 未解绑 {thread} {role}：{exc}", file=sys.stderr)
        return []
    if removed:
        record_unbound(thread, removed, cfg=cfg, log=log)
    return removed


def record_unbound(thread: str, roles, *, cfg: dict | None = None,
                   log=None, at: str = "") -> None:
    """Put ``session.unbound`` on the stream for each ended role (#196 P1-1).

    Clearing the map is only half the ending: the engine rebuilds the live
    participant list from the **event stream** every round
    (``engine._sync_assignments`` -> ``session_events.replay`` ->
    ``assignments.live_bindings``), so a binding cleared from the map alone
    comes back as a fresh assignment the next time the thread is scanned. The
    three exit points - ``close``, ``closeout``, ``back`` - must therefore
    leave the same trace, and it lives here so they cannot drift apart.

    ``log`` is the caller's writer: ``session_ledger.emit`` where the session
    stream is the target, ``store.log_event`` where the engine's ledger is.
    When ``log`` is omitted the event goes to ``session_ledger.emit``, which is
    the stream the engine replays.

    A failure is reported, never raised: the map write already happened and is
    the fact the reconciler reads, so a failed audit row must not undo it -
    ``fail_loud.md`` §2.3 asks that it be *said*, not that it be fatal.
    """
    wanted = [role for role in (roles or ())
              if role not in session_broker.KEPT_ROLES]
    if not wanted:
        return
    if log is None:
        from . import session_ledger
        for role in wanted:
            try:
                session_ledger.emit("session.unbound", cfg=cfg, role=role,
                                    **({"issue": int(thread.rsplit("#", 1)[-1])}
                                       if "#" in thread else {}))
            except (session_ledger.SessionLedgerError, ValueError, OSError) as exc:
                print(f"[警告] session.unbound 未落盘（{thread} {role}）：{exc}",
                      file=sys.stderr)
        return
    for role in wanted:
        log({"type": "session.unbound", "at": at, "thread": thread,
             "role": role, "by": "closeout"})
