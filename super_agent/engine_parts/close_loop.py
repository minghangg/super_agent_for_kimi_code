"""The close-out passes over the assignment ledger (ISS-130 cleanup, ISS-195).

Why this module exists
----------------------
``engine.py`` is one of the files over the 300-line target, and every close
fix used to add a method to it: the four-condition read, the two-round
reconciliation, the round scans. That is how it reached 4k lines - not with
one big write, but with a few dozen lines per fix. Moving one whole
responsibility out is what the incremental-architecture rule asks for.

Two passes live here, and the order between them is the contract:

* :func:`issue_closeouts` runs **first**. It ends the rows of any thread whose
  Issue is proved closed - including the rows a QA gate will never move, which
  is the half of ISS-195 that stayed ``working`` for a day.
* :func:`held_threads` runs **second**, over what is still held. Those rows
  still have a completion path (four conditions, two rounds, both in
  :mod:`super_agent.engine_parts.close`), so this pass must not short-circuit
  them.

Neither function touches the store: the caller passes the two probes, the two
writers and the log, exactly the shape the surrounding ``engine_parts`` modules
use. That is also what keeps them testable without building an engine.

**No mixin.** These are plain functions taking their dependencies, not a base
class reading ``self._foo``: a base that shares ``self`` with its host is not a
split, it is the same coupling moved to another file.
"""
from __future__ import annotations

from . import close as close_mod
from . import closeout as closeout_mod


def _limit(cfg: dict) -> int:
    """Round cap from ``engine.max_closed_thread_checks``, floored at 1."""
    engine_cfg = cfg.get("engine") or {}
    try:
        return max(1, int(engine_cfg.get("max_closed_thread_checks") or 10))
    except (TypeError, ValueError):
        return 10


def issue_closeouts(index: dict, *, cfg: dict, issue_state, conditions,
                    complete, stamp, log, now) -> list[dict]:
    """End the rows of every thread whose Issue is proved closed.

    ``conditions`` takes ``(thread, index)`` and returns one observed snapshot -
    the same four conditions the reconciliation uses, so an archival stamp can
    never claim a close-out the ledger could not prove. ``stamp`` is
    :func:`super_agent.assignments.archive_on_close`.

    ``limit`` bounds the probes: reading an Issue state is a live request and a
    measured ledger had 58 Issues with rows still open, so probing all of them
    every round to end a handful would be a steady cost with no ceiling.

    Both endings happen here, not only the stamp: a ``close_reconcile`` row on a
    proved-closed Issue goes through ``complete`` (see
    :func:`engine_parts.closeout.settle`). Leaving those to the two-round
    reconciliation was a dead end - its ``binding_cleared`` condition needs a
    registration cleanup no engine round performs (QA 7364390140).

    One bad thread is isolated. A settle that raises is logged as
    ``issue.closeout_failed`` and skipped, so one unreadable session cannot stop
    the rest of the round - the same rule :func:`held_threads` follows.
    """
    out = []
    for thread, issue in closeout_mod.due(index, issue_state=issue_state,
                                          limit=_limit(cfg)):
        try:
            snap = conditions(thread, index)
            out.append(closeout_mod.settle(index, thread, snap=snap, now=now(),
                                           complete=complete, stamp=stamp,
                                           log=log))
            _clear_failure(index, thread)
        except Exception as exc:  # noqa: BLE001  one bad thread is isolated
            streak = _failure_streak(index, thread)
            escalated = streak >= FAILURE_ROUNDS
            log({"type": ("issue.closeout_escalated" if escalated
                          else "issue.closeout_failed"),
                 "at": now(), "thread": thread, "issue": issue,
                 "rounds": streak,
                 "reason": f"{type(exc).__name__}: {exc}",
                 "level": "fault" if escalated else "info"})
            out.append({"thread": thread, "archived": [], "skipped": [],
                        "error": str(exc), "rounds": streak,
                        "escalated": escalated})
    return out


def escalated_failures(results) -> list[str]:
    """One line per thread whose close-out has failed ``FAILURE_ROUNDS`` times.

    A ``level: fault`` event with no consumer is exactly the shape
    ``fail_loud.md`` §2.3 forbids: "logged and otherwise unchanged" reads as
    healthy to every reader. The consumer is the round's health line - the
    engine appends these to ``health_errors`` and marks itself degraded, so a
    fault that survives stays visible in ``health.json`` and disappears the
    first round it works (``degraded`` is round-scoped).

    Chosen over ending the process (SR 7365233141 took ①): a close-out fault
    cannot corrupt state - the pass simply does not run - so degrading is the
    proportionate response, and it is the consumer that already exists.
    """
    return [f"issue close-out failing {item.get('rounds')} rounds on "
            f"{item.get('thread')}: {item.get('error')}"
            for item in (results or [])
            if item.get("escalated")]


#: Consecutive failing rounds before the fault is named as a fault.
#: ``fail_loud.md`` §2.3: the same error three rounds running must escalate, and
#: a per-round log line nobody reads is exactly the "looks fine, always broken"
#: shape that rule forbids. Three is the rule's number, not a guess.
FAILURE_ROUNDS = 3


def _clear_failure(index: dict, thread: str) -> None:
    """Forget this thread's failure streak: a round that worked is proof."""
    table = index.get("closeout_failures")
    if isinstance(table, dict):
        table.pop(thread, None)


def _failure_streak(index: dict, thread: str) -> int:
    """How many consecutive rounds this thread's close-out has failed.

    Kept in the index beside the schedule it describes, so a restart does not
    reset the count to zero and hide a permanent fault.
    """
    table = index.setdefault("closeout_failures", {})
    if not isinstance(table, dict):
        table = index["closeout_failures"] = {}
    entry = table.get(thread) if isinstance(table.get(thread), dict) else {}
    round_no = int((index.get("meta") or {}).get("run_count") or 0)
    rounds = int(entry.get("rounds") or 0)
    # Count once per round: two failures inside one round are one round of
    # evidence, the same rule the two-round streak follows.
    if entry.get("last_round") != round_no:
        rounds += 1
    table[thread] = {"rounds": rounds, "last_round": round_no}
    return rounds


def held_threads(index: dict, *, cfg: dict, reconcile, log, now) -> list[dict]:
    """Reconcile every thread still holding a release.

    Runs after :func:`issue_closeouts`, so what it sees is genuinely open. A
    thread whose reconcile raises is logged and reported as pending rather than
    dropped: a stopped scan and a clean scan must not look the same.
    """
    out = []
    for thread in close_mod.held_threads(index)[:_limit(cfg)]:
        try:
            out.append(reconcile(index, thread))
        except Exception as exc:  # noqa: BLE001  one bad thread is isolated
            log({"type": "close_reconcile.blocked", "at": now(),
                 "thread": thread, "reason": f"{type(exc).__name__}: {exc}"})
            out.append({"thread": thread, "status": "pending",
                        "completed": [], "reason": str(exc)})
    return out


def reconcile_close(index: dict, thread: str, *, terminal, resolve_paths,
                    reconcile_stream, log, now) -> dict:
    """Reconcile the session stream for a thread whose assignments all ended.

    Refuses while any assignment is not terminal: reconciling a stream against
    half-finished work would compare two different versions of the truth.

    ``resolve_paths`` raises when the deployment declares no stream - a
    configured state, not a fault, and the caller's to report. A reconcile that
    raises is recorded as ``thread.reconciled`` with ``ok=False`` and returned,
    never swallowed: an unreadable comparison and a clean one must not look the
    same.
    """
    recs = [rec for rec in (index.get("assignments") or {}).values()
            if str(rec.get("thread") or "") == thread]
    unfinished = [rec["id"] for rec in recs
                  if str(rec.get("status") or "") not in terminal]
    if unfinished:
        return {"ok": False, "reason": "assignments not completed",
                "unfinished": sorted(unfinished)}
    try:
        events_path, sessions_path = resolve_paths()
        report = reconcile_stream(events_path, sessions_path, None)
        server_supplied = bool(report.get("server_supplied"))
        log({"type": "thread.reconciled", "at": now(),
             "thread": thread, "ok": bool(report.get("ok")),
             "server_supplied": server_supplied,
             "diff": report.get("diff_non_empty") or []})
        return {"ok": bool(report.get("ok")), "server_supplied": server_supplied,
                "diff": report.get("diff_non_empty") or []}
    except Exception as exc:  # noqa: BLE001  a failed reconcile is reported
        log({"type": "thread.reconciled", "at": now(), "thread": thread,
             "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return {"ok": False, "server_supplied": False,
                "error": f"{type(exc).__name__}: {exc}"}


def archive_pass(index: dict, *, failed, archive_thread, summary) -> int:
    """Archive every thread with a delivery waiting; skip threads that failed.

    ``failed`` is the round's failed-thread set. A thread whose read failed this
    round is **skipped, not archived**: its state is partly read, so "nothing is
    waiting" is not a fact about it - and an archive is not reversible.

    ``summary`` collects the two outcome lists the round publishes. Returns the
    number of threads attempted, so "the pass ran and found nothing" and "the
    pass did not run" stay distinguishable in the round report.
    """
    threads = sorted({str(rec.get("thread") or "")
                      for rec in (index.get("assignments") or {}).values()
                      if str(rec.get("status") or "") in
                      ("waiting_review", "waiting_release")})
    attempted = 0
    for thread in threads:
        if not thread or thread in failed:
            continue
        attempted += 1
        result = archive_thread(thread, index)
        summary.setdefault("archived", []).extend(result["archived"])
        summary.setdefault("archive_blocked", []).extend(result["blocked"])
    return attempted
