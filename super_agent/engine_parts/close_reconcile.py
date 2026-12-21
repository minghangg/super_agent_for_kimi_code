"""The archive pass and the close-out passes, over one explicit context.

Why this module exists (P4-7 后续队列): ``engine.py`` still held the *wiring* of
the archive/close domain - which seam the archive pass calls, which two readers
decide a close condition, which pass runs first. The rules themselves already
lived in ``archive``/``close``/``closeout``/``close_loop``; what stayed behind
was a dozen methods that only assembled callables, and each one was another
reason the file could not shrink.

These are plain functions over an explicit :class:`CloseContext`, the same shape
``review_routes``, ``at_routes`` and ``refusal_ledger`` took. The context carries
the **values** (store, cfg) and the **seams** the engine supplies; nothing here
reads an attribute of the engine object, so a fake context can drive every
branch.

The order that must not move with the code:

* the archive pass runs **before** the close-out passes, so a delivery reviewed
  this round is archived this round and the archived-sid guard applies from the
  next dispatch on;
* close-outs run **before** the held-thread scan (:func:`close_loop.issue_closeouts`
  ends what a QA gate will never move, and what survives it is genuinely open);
* a failing close-out is isolated per thread - one unreadable session cannot
  stop the rest of the round.

Two endings stay distinguishable because two writers exist: ``archive_thread``
moves a row to ``waiting_release`` (a session was archived), and the close-out
stamp writes ``archived_at`` without touching ``status``. Merging them here
would make the second look like the first.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import assignments as asg_mod
from ..store import action_id
from . import archive as archive_mod
from . import close as close_mod
from . import close_loop as close_loop_mod
from . import closeout as closeout_mod


@dataclass(frozen=True)
class CloseContext:
    """The store, the config and the engine seams this module may call.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine.close_conditions`` or
    ``engine._running_tasks``) is still what runs. ``reconcile`` and
    ``conditions`` are separate fields on purpose: a test replaces one of them
    and expects the pass to use the replacement, not a copy.
    """

    store: object
    cfg: dict
    now: Callable[[], str]
    issue_state: Callable[[object], str]
    binding_roles: Callable[[str], list[str]]
    running_tasks: Callable[[str], tuple]
    read_back: Callable[[str], bool]
    archive_one: Callable[[str], tuple]
    mark_blocked: Callable[..., None]
    clear_refused: Callable[..., int]
    session_stream: Callable[[], tuple]
    reconcile_stream: Callable[..., dict]
    conditions: Callable[[str, dict], dict]
    reconcile: Callable[[dict, str], dict]


def read_back(session_api, sid: str) -> bool:
    """``archived is True`` for ``sid``; False on any doubt.

    The read-back, not the archive call, is what decides "really archived": the
    caller uses it to refuse a dispatch, so an unreadable answer must be
    ``False`` rather than an exception.
    """
    try:
        info = session_api().session_info(sid)
    except Exception:  # noqa: BLE001  doubt is not proof
        return False
    return bool((info or {}).get("archived"))


def archive_one(sid: str, *, session_api) -> tuple[bool, str]:
    """Archive one sid through the session API (the one backend, P6-4)."""
    return archive_mod.one(sid, session_api=session_api)


def binding_roles(thread: str, *, load_ledger, keys_of) -> list[str]:
    """Roles still registered for ``thread``, across both key spellings.

    ``issue_cli`` writes ``<project>#<n>``; the engine keys
    ``<owner>/<repo>#<n>``. Reading one spelling made every CLI-written binding
    invisible, so ``binding_cleared`` stayed false and closed threads looped in
    ``close_reconcile`` (ISS-195: 165 rounds each).
    """
    ledger = load_ledger()
    for key in keys_of(thread):
        entry = ledger.get(key)
        if isinstance(entry, dict):
            return close_mod.binding_roles(entry)
    return []


def running_tasks(sid: str) -> tuple[list, str]:
    """``(running, skipped)`` for one sid; an unreadable table is not idle.

    The table comes from the session service, so this is the one close
    condition that needs no engine state at all - which is why it moved here
    whole rather than behind a seam.
    """
    if not sid:
        return [], "no sid"
    try:
        from .. import direct
        rows = direct.tasks(sid)
    except Exception as exc:  # noqa: BLE001  unreadable is not idle
        return [], f"unreadable: {type(exc).__name__}"
    return close_mod.running_tasks(rows)


def archive_thread(ctx: CloseContext, thread: str,
                   index: dict | None = None) -> dict:
    """Archive a thread's delivered rows, idempotently.

    ``index`` is loaded and saved only when the caller passes none: the round
    already holds one, and saving it mid-pass would publish half a round.
    """
    save = index is None
    index = ctx.store.load_index() if index is None else index
    out = archive_pass(ctx).run(index, thread)
    if save:
        ctx.store.save_index(index)
    return out


def archive_pass(ctx: CloseContext) -> archive_mod.ArchivePass:
    """One thread's archive pass, wired from this context's seams.

    ``note_refusal`` gets the Issue probe and the event sink explicitly: the
    decision lives in :mod:`engine_parts.archive`, and handing it the engine
    object was the one remaining way that module reached into the host.
    """
    return archive_mod.ArchivePass(
        store=ctx.store, gate=asg_mod.qa_gate, action_id=action_id,
        note_refusal=lambda idx, aid, rec, why: archive_mod.note_qa_refusal(
            idx, aid, rec, why, now=ctx.now(), issue_state=ctx.issue_state,
            log=ctx.store.log_event),
        mark_blocked=ctx.mark_blocked, archive_one=ctx.archive_one,
        read_back=ctx.read_back,
        record=lambda rec, delivery, stamp: archive_mod.record_archived(
            rec, delivery=delivery, now=stamp),
        write=ctx.store.log_event, now=ctx.now)


def close_conditions(ctx: CloseContext, thread: str, index: dict) -> dict:
    """The four conditions that make a closed thread provable.

    Every answer is a live read: ``read_back`` is not cached, so two rounds
    saying "archived" are two independent observations.
    """
    recs = [rec for rec in (index.get("assignments") or {}).values()
            if str(rec.get("thread") or "") == thread]
    issue = next((int(rec["issue"]) for rec in recs
                  if rec.get("issue") is not None), None)
    return close_mod.conditions(
        recs,
        issue_state=ctx.issue_state(issue) if issue is not None else "unknown",
        binding_roles=ctx.binding_roles(thread),
        archived_of=ctx.read_back,
        running_of=ctx.running_tasks)


def reconcile_thread(ctx: CloseContext, index: dict, thread: str) -> dict:
    """One observation of one held thread; the record lives in the index."""
    return close_mod.reconcile(
        index, thread, conditions=lambda: ctx.conditions(thread, index),
        enter_reconcile=asg_mod.enter_close_reconcile, complete=asg_mod.complete,
        clear_refused=ctx.clear_refused, log=ctx.store.log_event, now=ctx.now())


def round_closed_threads(ctx: CloseContext, index: dict) -> list[dict]:
    """Reconcile held releases; close-outs ran first, so these are still open."""
    return close_loop_mod.held_threads(
        index, cfg=ctx.cfg, reconcile=lambda idx, thread: ctx.reconcile(idx, thread),
        log=ctx.store.log_event, now=ctx.now)


def round_issue_closeouts(ctx: CloseContext, index: dict) -> list[dict]:
    """End the rows of every thread whose Issue is closed (ISS-195).

    The trigger is the Issue's own state through the memo (only ``closed`` is
    remembered), so a reopened Issue re-enters and no row is ended on a guess.
    """
    return close_loop_mod.issue_closeouts(
        index, cfg=ctx.cfg, issue_state=ctx.issue_state,
        conditions=ctx.conditions, complete=asg_mod.complete,
        stamp=closeout_mod.stamp, log=ctx.store.log_event, now=ctx.now)


def reconcile_close(ctx: CloseContext, thread: str, index: dict) -> dict:
    """Close a thread: every assignment completed, then reconcile the stream.

    Refuses while any assignment is unfinished and records the report as
    ``thread.reconciled`` either way (see :func:`close_loop.reconcile_close`).
    """
    return close_loop_mod.reconcile_close(
        index, thread, terminal=asg_mod.TERMINAL_STATES,
        resolve_paths=ctx.session_stream,
        reconcile_stream=ctx.reconcile_stream,
        log=ctx.store.log_event, now=ctx.now)
