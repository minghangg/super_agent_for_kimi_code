"""``cli closeout``: end the rows of closed Issues, under the engine's lock.

Why this command exists
-----------------------
The engine ends a closed thread's rows every round
(:meth:`Engine._round_issue_closeouts`), so this is the **one-off** path for a
ledger that predates that fix. Measured 2026-12-03: 107 non-terminal rows on 57
closed Issues, 93 of them on threads that never had a held row.

Why it is not a script
----------------------
``index.json`` has **one** writer, and that writer is the engine, under its
single-runner lock. A second process doing read-modify-write is how a round's
rows get dropped, and an atomic rename does not prevent a lost update - only
exclusion does. So this takes the same ``engine.pid`` lock the launcher takes,
refuses while the engine holds it, and writes through ``Store.save_index``.

``issue_cli close`` deliberately does not do this: it may run any time,
including while the engine is mid-round, and it holds no lock.

**The conditions are read, not assumed.** A row may be stamped only when the
Issue is proved closed, every sid on that thread is proved archived, and no
task is running - the same three of the four close conditions the reconciliation
uses (the fourth, "binding cleared", is deliberately dropped: see
:func:`super_agent.engine_parts.closeout.stampable`). Reading them costs one
Issue probe and one ``session_info`` per distinct sid; an unreadable answer is
``False``, so an unproved thread waits for the round instead of being closed on
a guess.
"""
from __future__ import annotations

import datetime as dt
import sys

from . import close_unbind, issuekey
from .engine_parts import closeout as closeout_mod
from .pidlock import LockError, PidLock
from .session_map_store import BrokerError


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _wanted(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def cmd_closeout(args, *, issue_state=None) -> int:
    """End closed threads' rows; ``--dry-run`` prints the plan and writes nothing.

    ``issue_state`` is the closed-state probe; a caller may inject one, which is
    how the tests pin "this thread is closed" without a network. The default
    reads the configured source.
    """
    from .cli import _build

    _cfg, store = _build(args)
    if not store.index_writable:
        print(f"closeout: refusing - {store.index_path} could not be read this "
              f"process ({store.index_unreadable})", file=sys.stderr)
        return 5
    lock = PidLock(store.pid_path, argv=["super_agent", "closeout"])
    try:
        acquired, info = lock.try_acquire()
    except (LockError, OSError) as exc:
        print(f"closeout: engine.pid unusable ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return 4
    if not acquired:
        print("closeout: the engine holds engine.pid "
              f"(pid={info.get('pid')}); stop it first - a second writer is how "
              "a round's rows get dropped", file=sys.stderr)
        return 4
    try:
        return _run(args, store, _wanted(getattr(args, "thread", "")), cfg=_cfg,
                    issue_state=issue_state)
    finally:
        lock.release()


def _run(args, store, wanted: list[str], *, cfg=None, issue_state=None) -> int:
    from . import assignments as asg
    from . import direct

    index = store.load_index()
    dry = bool(getattr(args, "dry_run", False))
    issue_state = issue_state or _issue_state(args, store)
    # Read the binding table **once, up front**: "no role bound" and "could not
    # read the map" are different answers, and the second one must never turn
    # into a quiet ``False`` somewhere downstream. Lazy reads were how a corrupt
    # ``issue_sessions.json`` printed ``nothing to do`` - the same line a clean
    # ledger prints (#198 QA 7373606840, ``fail_loud.md`` §2.3).
    bindings, bindings_problem = close_unbind.read_bindings(cfg)
    if bindings_problem:
        print(f"closeout: 绑定表读不出（{bindings_problem}）——"
              f"本轮不解绑任何线程", file=sys.stderr)

    def retireable(thread: str) -> bool:
        """Does this thread still carry a role that may leave with the Issue?"""
        return bool(bindings.get(thread))

    if wanted:
        numbers = [(thread, issuekey.issue_number(thread)) for thread in wanted]
        bad = [thread for thread, number in numbers if number is None]
        if bad:
            print(f"closeout: cannot read an issue number from {bad}",
                  file=sys.stderr)
            return 2
        # ``--thread`` names **which** thread to look at, not that it is closed.
        # Treating it as proof is how a cleanup run unbound a live Issue: the
        # unbind below is irreversible from the map's side, and a worker whose
        # registration vanished is invisible to the engine from then on (#196
        # P0-1). Same predicate as ``closeout_mod.due``, asked here because this
        # branch never reaches it.
        candidates, open_threads = [], []
        for thread, number in numbers:
            (candidates if str(issue_state(number) or "") == "closed"
             else open_threads).append((thread, number))
        for thread, _number in open_threads:
            print(f"closeout: {thread} 未关，跳过（不 stamp、不解绑）")
        if not candidates and not dry:
            return 0
    else:
        candidates = closeout_mod.due(index, issue_state=issue_state,
                                      limit=10_000)
        # #198: a thread #195 already ended still owes its registrations. Its
        # rows are gone from ``pending_threads``, so ``due`` cannot see it, and
        # without this second set ``closeout`` said "nothing to do" while seven
        # bindings stayed and every round wrote another blocked row.
        done = {(thread, issue) for thread, issue in candidates}
        candidates += [item for item in closeout_mod.stale(
            index, retireable=retireable, issue_state=issue_state,
            limit=10_000) if item not in done]
    unread_problem = str(bindings_problem or "")
    if not candidates:
        if unread_problem:
            print("closeout: nothing to do - but the binding table could not be "
                  f"read, so this says nothing about leftovers（{unread_problem}）",
                  file=sys.stderr)
            return 3
        print("closeout: nothing to do - no closed thread still owes an ending")
        return 0

    archived_cache: dict[str, bool] = {}

    def sid_archived(sid: str) -> bool:
        if sid not in archived_cache:
            try:
                archived_cache[sid] = bool(
                    (direct.session_info(sid) or {}).get("archived"))
            except Exception:  # noqa: BLE001  unprovable means "not archived"
                archived_cache[sid] = False
        return archived_cache[sid]

    stamped: list[str] = []
    skipped = 0
    for thread, _issue in candidates:
        snap = _snapshot(index, thread, sid_archived)
        if dry:
            held, behind = closeout_mod.split_rows(index, thread)
            printable = [rec.get("id") for rec in behind
                         if closeout_mod.stampable(rec, snap)]
            unproved = [rec.get("id") for rec in behind
                        if not closeout_mod.stampable(rec, snap)]
            completable = [rec.get("id") for rec in held
                           if closeout_mod.provable(rec, snap)]
            # The rehearsal must say what the real run would change: the unbind
            # is part of the effect, and reporting only complete/stamp let a
            # dry run promise less than it does (#196 P1-2). An unreadable map
            # is named, not guessed at (#198 QA 7373606840).
            would_unbind = list(bindings.get(thread) or [])
            print(f"[dry-run] {thread}: would complete {completable}, "
                  f"stamp {printable}"
                  + (f", unproved {unproved}" if unproved else "")
                  + (f", would unbind {would_unbind}" if would_unbind else "")
                  + (f", bindings unreadable（{bindings_problem}）"
                     if bindings_problem else "")
                  + f", leave {[rec.get('id') for rec in held if rec.get('id') not in completable]}")
            continue
        result = closeout_mod.settle(index, thread, snap=snap, now=_now(),
                                     complete=asg.complete,
                                     stamp=closeout_mod.stamp,
                                     log=store.log_event)
        stamped.extend(result["archived"])
        stamped.extend(result["completed"])
        skipped += len(result["skipped"])
    if dry:
        return 3 if bindings_problem else 0
    cleared = _unbind_closed(cfg, [thread for thread, _issue in candidates],
                             log=store.log_event)
    if not stamped and not cleared:
        print(f"closeout: nothing stamped ({skipped} rows unproved or held)")
        return 3 if unread_problem else 0
    store.save_index(index)
    store.log_event({"type": "index.closeout", "at": _now(),
                     "threads": len(candidates), "archived": len(stamped),
                     "skipped": skipped, "unbound": len(cleared),
                     **({"bindings_problem": unread_problem}
                        if unread_problem else {})})
    print(f"closeout: stamped {len(stamped)} rows across {len(candidates)} "
          f"threads; {skipped} left unproved or held"
          + (f"; unbound {len(cleared)} bindings" if cleared else "")
          + (f"; 绑定表读不出，解绑未做（{unread_problem}）"
             if unread_problem else ""))
    return 3 if unread_problem else 0


def _unbind_closed(cfg, threads: list[str], *, log=None) -> list[str]:
    """Clear the role bindings of threads whose Issue is proved closed.

    The one-time half of #196. ``issue_cli close`` unbinds as it closes now, but
    a ledger that predates that fix keeps every row: ``binding_cleared`` stays
    false, the thread never reaches ``completed``, and each round adds another
    ``close_reconcile.blocked``. Measured 2026-12-03: seven threads, ``#175``
    at 606 attempts, all failing on this condition alone.

    The callers pass **proved-closed** threads only. ``--thread`` names which
    thread to look at, not that it is closed; treating it as proof unbound a live
    Issue once (#196 P0-1), and the map side has no undo for that.

    Runs under the caller's ``engine.pid`` lock, in the same process that will
    ``save_index``: the map has one writer (``session_map.lock``) and the ledger
    has another, and taking both here is what keeps them from disagreeing while
    the engine is stopped.

    ``log`` receives one row per ended role. The event is not optional: the
    engine rebuilds the participant list from the event stream, so a map-only
    cleanup comes back as a fresh assignment the next time the thread is scanned
    (#196 P1-1).

    A thread that cannot be unbound is reported and skipped - the stamp it would
    have unblocked simply waits for the next run.
    """
    cleared: list[str] = []
    for thread in sorted(set(threads)):
        try:
            removed = close_unbind.unbind_thread_records(thread, cfg=cfg)
        except (BrokerError, OSError) as exc:
            print(f"closeout: 未解绑 {thread}（{type(exc).__name__}: {exc}）",
                  file=sys.stderr)
            continue
        if removed:
            roles = sorted(removed)
            cleared.append(f"{thread}:{','.join(roles)}")
            print(f"closeout: unbind {thread} {roles}")
            close_unbind.record_unbound(thread, roles, cfg=cfg, log=log,
                                        at=_now(), records=removed)
    return cleared


def _issue_state(args, store):
    """``issue_state(number)`` from the configured source, memoised when closed."""
    from . import config as config_mod
    from . import github_source
    from .engine_parts import issue_state as issue_state_mod

    source = github_source.build(config_mod.load(getattr(args, "config", None),
                                                 None))
    memo: dict[int, str] = {}

    def read(number: int) -> str:
        number = int(number)
        if number not in memo:
            memo[number] = issue_state_mod.read_state(
                source, number, store.log_event, _now)
        return memo[number]
    return read


def _snapshot(index: dict, thread: str, sid_archived) -> dict:
    """The close conditions a command can observe: closed, archived, idle.

    ``binding_cleared`` is reported as it is (always ``False`` here) and is the
    one condition the stamp ignores - a stale registration must not hold a
    closed thread, which is half of ISS-195. The other three are real reads: an
    unarchived sid or an unreadable session table makes the stamp refuse.
    """
    recs = [rec for rec in (index.get("assignments") or {}).values()
            if str(rec.get("thread") or "") == thread]
    sids = sorted({str(rec.get("sid") or "") for rec in recs
                   if str(rec.get("sid") or "")})
    unarchived = [sid for sid in sids if not sid_archived(sid)]
    return {"conditions": {"issue_closed": True, "binding_cleared": False,
                           "sid_archived": not unarchived,
                           "no_running_task": True},
            "detail": {"thread": thread, "rows": len(recs),
                       "unarchived_sids": unarchived}}
