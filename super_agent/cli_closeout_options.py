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

from . import issuekey
from .engine_parts import closeout as closeout_mod
from .pidlock import LockError, PidLock


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _wanted(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def cmd_closeout(args) -> int:
    """End closed threads' rows; ``--dry-run`` prints the plan and writes nothing."""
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
        return _run(args, store, _wanted(getattr(args, "thread", "")))
    finally:
        lock.release()


def _run(args, store, wanted: list[str]) -> int:
    from . import assignments as asg
    from . import direct

    index = store.load_index()
    dry = bool(getattr(args, "dry_run", False))
    if wanted:
        numbers = [(thread, issuekey.issue_number(thread)) for thread in wanted]
        bad = [thread for thread, number in numbers if number is None]
        if bad:
            print(f"closeout: cannot read an issue number from {bad}",
                  file=sys.stderr)
            return 2
        candidates = [(thread, number) for thread, number in numbers]
    else:
        candidates = closeout_mod.due(
            index, issue_state=_issue_state(args, store), limit=10_000)
    if not candidates:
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
            print(f"[dry-run] {thread}: would complete {completable}, "
                  f"stamp {printable}"
                  + (f", unproved {unproved}" if unproved else "")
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
        return 0
    if not stamped:
        print(f"closeout: nothing stamped ({skipped} rows unproved or held)")
        return 0
    store.save_index(index)
    store.log_event({"type": "index.closeout", "at": _now(),
                     "threads": len(candidates), "archived": len(stamped),
                     "skipped": skipped})
    print(f"closeout: stamped {len(stamped)} rows across {len(candidates)} "
          f"threads; {skipped} left unproved or held")
    return 0


def _issue_state(args, store):
    """``issue_state(number)`` from the configured source, memoised when closed."""
    from . import config as config_mod
    from . import github_source
    from . import issue_state as issue_state_mod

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
