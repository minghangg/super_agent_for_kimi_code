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


def read_bindings(cfg: dict | None = None) -> tuple[dict, str]:
    """``(thread -> roles, problem)``: the whole map, plus why it was unreadable.

    The read is :func:`super_agent.session_map_io.read_map_or_problem`, which
    keeps "unreadable" out of "empty". The mapping to retireable roles belongs
    here because ``KEPT_ROLES`` is this module's rule.

    :func:`unbind_thread` still answers ``{}`` for both - right for a writer
    that has just been told which roles to remove, wrong for a caller that
    **decides** whether to unbind. Reading through ``session_broker`` gave the
    latter ``{}`` on a corrupt file, so ``cli closeout`` printed ``nothing to
    do`` - the same line a clean ledger prints - and none of the seven stale
    threads were unbound (#198 QA 7373606840).
    """
    from . import session_ledger, session_map_io

    data, problem = session_map_io.read_map_or_problem(
        session_ledger.issue_sessions_path(cfg))
    if problem:
        return {}, f"issue_sessions.json {problem}"
    return ({thread: roles_to_unbind(entry) for thread, entry in data.items()},
            "")


def retireable_roles(thread: str, *, cfg: dict | None = None) -> tuple[list[str], str]:
    """``(roles, problem)`` for one thread; see :func:`read_bindings`."""
    ledger, problem = read_bindings(cfg)
    return list(ledger.get(thread) or []), problem


def unbind_thread(thread: str, cfg: dict | None = None) -> list[str]:
    """End every retireable role of ``thread``; returns the roles removed.

    A thread with nothing to remove answers ``[]`` rather than raising: "already
    clear" is the normal state for a second run, and turning it into an error
    would make an idempotent command fail on its second use.

    The removed **records** are available through :func:`unbind_thread_records`
    for callers that must write an event carrying ``sid``; this form stays for
    the ones that only report.
    """
    return sorted(unbind_thread_records(thread, cfg=cfg))


def unbind_thread_records(thread: str, cfg: dict | None = None) -> dict:
    """``{role: record}`` removed from ``thread``; ``{}`` when nothing was bound.

    The record carries ``session``, which is the ``sid`` an unbound event must
    name for ``replay`` to apply it (#196 r3). Returning only role names forced
    every caller to re-read the map after the delete - and the map no longer
    has the row.
    """
    entry = session_broker.read_issue_sessions(cfg).get(thread)
    roles = roles_to_unbind(entry)
    if not roles:
        return {}
    result = session_broker.unbind_role(thread, roles, cfg=cfg)
    return (result or {}).get("removed") or {}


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
    for thread, role, record in removed:
        print(f"解绑 {thread} {role}（归档后契约结束）")
        record_unbound(thread, [role], cfg=cfg, log=log,
                       records={role: record})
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
        removed = unbind_roles(thread, [role], cfg=cfg)
    except (session_broker.BrokerError, OSError) as exc:
        print(f"  [警告] 未解绑 {thread} {role}：{exc}", file=sys.stderr)
        return []
    if removed:
        record_unbound(thread, sorted(removed), cfg=cfg, log=log, records=removed)
    return sorted(removed)


def unbound_row(thread: str, role: str, record: dict, *, at: str) -> dict:
    """The one ``session.unbound`` row shape (#196 r3).

    ``sid`` is not decoration: ``session_events.replay`` recognises an unbound
    row only when it names a session (``elif kind == UNBOUND and sid``), so a
    row without it is dropped on read and the ending never happened. That is
    exactly how r2 shipped a fix that wrote two rows nobody could use.

    ``issue`` and ``thread`` are both carried because the two writers address
    the same ``events.jsonl`` and each reader knows a different spelling: the
    engine keys by ``thread``, the session ledger by ``issue``.
    """
    row = {"type": "session.unbound", "at": at, "thread": thread,
           "role": role, "sid": str((record or {}).get("session") or "")}
    if "#" in thread:
        tail = thread.rsplit("#", 1)[-1]
        if tail.isdigit():
            row["issue"] = int(tail)
    return row


def _claimed_sid(thread: str, role: str, cfg: dict | None = None) -> str:
    """The session that claimed ``thread``/``role``, looked up as a last resort.

    A caller that removed the row first has the record in hand and passes it.
    A caller that does not (a one-line audit write, or a test that drives this
    function directly) still must name a session: an unbound row without ``sid``
    is dropped by ``replay``, so the ending would silently not happen (#196 r3).

    Two sources, strongest first: the map row (still there when this is called
    before a delete), then the newest ``session.bound`` for the same thread and
    role in the stream. Neither answer is invented - an unknown claim stays
    empty, and the caller sees the warning rather than a row that cannot apply.
    """
    entry = session_broker.read_issue_sessions(cfg).get(thread)
    if isinstance(entry, dict):
        record = entry.get(role)
        if isinstance(record, dict) and record.get("session"):
            return str(record["session"])
    try:
        from . import session_events, session_ledger
        rows = session_events.load_events(session_ledger.events_path(cfg))
    except (OSError, ValueError):
        return ""
    number = int(thread.rsplit("#", 1)[-1]) if thread.rsplit("#", 1)[-1].isdigit() else None
    found = ""
    for row in rows:
        if row.get("type") != session_events.BOUND:
            continue
        if str(row.get("role") or "") != role:
            continue
        if number is not None and row.get("issue") not in (None, number):
            continue
        found = str(row.get("sid") or "")
    return found


def record_unbound(thread: str, roles, *, cfg: dict | None = None,
                   log=None, at: str = "", records: dict | None = None) -> None:
    """Put ``session.unbound`` on the stream for each ended role (#196 P1-1).

    Clearing the map is only half the ending: the engine rebuilds the live
    participant list from the **event stream** every round
    (``engine._sync_assignments`` -> ``session_events.replay`` ->
    ``assignments.live_bindings``), so a binding cleared from the map alone
    comes back as a fresh assignment the next time the thread is scanned. The
    three exit points - ``close``, ``closeout``, ``back`` - must therefore
    leave the same trace, and it lives here so they cannot drift apart.

    ``records`` maps role to the binding record that was removed, which is
    where ``sid`` comes from - a caller that has no record yet (``unbind_one``
    removes first) passes it. A role with no known sid still gets a row, but
    the row is honest about it: an empty ``sid`` is what replay refuses.

    ``log`` is the caller's writer: ``session_ledger.emit`` where the session
    stream is the target, ``store.log_event`` where the engine's ledger is.
    Both write the same ``events.jsonl``; the row shape is decided once above,
    so the two branches cannot disagree about fields.

    A failure is reported, never raised: the map write already happened and is
    the fact the reconciler reads, so a failed audit row must not undo it -
    ``fail_loud.md`` §2.3 asks that it be *said*, not that it be fatal.
    """
    wanted = [role for role in (roles or ())
              if role not in session_broker.KEPT_ROLES]
    if not wanted:
        return
    known = records or {}
    for role in wanted:
        record = known.get(role) or {}
        if not (record or {}).get("session"):
            record = {"session": _claimed_sid(thread, role, cfg=cfg)}
        row = unbound_row(thread, role, record, at=at)
        if log is not None:
            log(row)
            continue
        from . import session_ledger
        try:
            session_ledger.emit(row["type"], cfg=cfg, role=row["role"],
                                sid=row["sid"],
                                **({"issue": row["issue"]} if "issue" in row else {}))
        except (session_ledger.SessionLedgerError, ValueError, OSError) as exc:
            print(f"[警告] session.unbound 未落盘（{thread} {role}）：{exc}",
                  file=sys.stderr)
