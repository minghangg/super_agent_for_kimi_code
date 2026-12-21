"""Replay: rebuilding local state from the source, one thread and one outbox.

Why this module exists (P4-7 后续队列): ``engine.py`` still held the whole
replay domain - rebuilding one thread's index entry and replaying the outbox.
Neither decision needs the engine object: they read the store, the source and a
handful of explicit seams. What stayed behind was wiring, and each method was
another reason the file could not shrink.

The person-facing ``status`` report moved out with the same batch, to
:mod:`engine_parts.status_report` - it is a read of the index, not a rebuild of
it, and keeping both in one module pushed it past the 300 logic-line target.

These are plain functions over an explicit :class:`ReplayContext`, the same
shape ``close_reconcile``, ``review_routes`` and ``refusal_ledger`` took. The
context carries the **values** (store, cfg) and the **seams** the engine
supplies; nothing here reads an attribute of the engine object, so a fake
context can drive every branch.

The rules that must not move with the code:

* **a replay never advances a cursor it could not prove** - ``rebuild_issue``
  writes the cursor only after the walk reached page 1 *and* its page intervals
  form one unbroken run, and it leaves the round's copy to the round's own
  write-back (#130 QA P0-2/P0-3);
* **only ``prepared`` actions are replayed** - ``in_flight``/``uncertain`` may
  have landed, so they are reconciled against the remote side and never
  re-sent (``replay_prepared`` / ``reconcile_uncertain``).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .. import batch as batch_mod
from .. import batch_queue as queue_mod
from .. import github_source, issuekey
from . import collect as collect_mod
from . import round as round_mod


@dataclass(frozen=True)
class ReplayContext:
    """The store, the config and the engine seams this module may call.

    Every seam is resolved by the engine at call time, so an instance-level
    override (a test patching ``engine._dispatch``) is
    still what runs. ``dispatch`` is a field rather than a call to a module
    function for exactly that reason: replay must re-use the engine's single
    guarded exit, not a second copy of it.
    """

    store: object
    cfg: dict
    now: Callable[[], str]
    thread_key: Callable[[object], str]
    triage: Callable[[dict], tuple[str, str]]
    prepared_requirement_error: Callable[[dict], str]
    dispatch: Callable[..., dict]
    pause_read: Callable[..., None]
    append_needs_person: Callable[[dict, str, dict], bool]
    block_cursor: Callable[[str], None]


def replay(ctx: ReplayContext, source, issue: int) -> dict:
    """Rebuild one issue's index entry from the source. Read-only."""
    issue = int(issue)
    index = ctx.store.load_index()
    cursor = ctx.store.load_cursor()
    key = ctx.thread_key(issue)
    previous = (index.get("issues") or {}).get(key) or {}
    kept = [dict(row) for row in (previous.get("needs_person") or [])
            if isinstance(row, dict)]
    rec = dict(previous)
    rec.update({"state": "needs_person" if kept else "idle", "comments_seen": 0,
                "needs_person": kept, "title": source.title(issue),
                "rebuilt_at": ctx.now()})
    # ``paged()`` is never cached (#134 P1-2).
    comments = collect_mod.replay_rows(source, issue,
                                       github_source.paged_batch)
    for comment in comments:
        cid = int(comment["id"])
        rec["comments_seen"] += 1
        state, reason = ctx.triage(comment)
        if state == "needs_person":
            rec["state"] = "needs_person"
            if not any(row.get("comment_id") == cid for row in rec["needs_person"]):
                rec["needs_person"].append({"comment_id": cid, "reason": reason,
                                            "at": ctx.now()})
        elif rec["state"] == "idle":
            rec["state"] = "tracked"
    rec["last_comment_id"] = max((int(c["id"]) for c in comments), default=0)
    index.setdefault("issues", {})[key] = rec
    index.setdefault("meta", {})["updated_at"] = ctx.now()
    index["meta"]["rebuilt_issue"] = issue
    ctx.store.save_index(index)
    cursor.setdefault("issues", {})[key] = rec["last_comment_id"]
    ctx.store.save_cursor(cursor)
    # Read the gap *after* the save: the answer is about what a round would
    # see now, and one rebuilt thread must not hide the others (#87 P0-2).
    gap = ctx.store.cursor_gaps(cursor.get("issues") or {})
    ctx.store.log_event({"type": "replay.rebuilt", "at": ctx.now(), "issue": issue,
                         "comments": rec["comments_seen"],
                         "cursor_gap": len(gap),
                         "external_actions":
                             ctx.store.load_counters().get("external_actions", 0)})
    return {"issue": issue, "comments": rec["comments_seen"],
            "state": rec["state"], "cursor_gap": gap,
            "external_actions": ctx.store.load_counters()
            .get("external_actions", 0)}


def replay_prepared(ctx: ReplayContext) -> list[dict]:
    """Replay only actions recorded as ``prepared`` (certain not to have run).

    ``in_flight`` and ``uncertain`` records are deliberately excluded: they
    may have landed, so they go through :func:`reconcile_uncertain` instead.
    Each replay reuses the exact record key (``reuse_action_id``): the
    attempt already exists, so it must not fork a second attempt id.
    """
    out = []
    for rec in ctx.store.recover_outbox()["replayable"]:
        payload = rec.get("payload") or {}
        action = {"kind": rec.get("kind") or rec.get("verb"),
                  "assignment_id": rec.get("assignment_id"),
                  "input_ref": rec.get("input_ref") or rec.get("comment_id"),
                  "issue": rec.get("issue") if rec.get("issue") is not None
                  else payload.get("issue"),
                  "event": payload.get("event"),
                  "payload": payload.get("payload") if isinstance(
                      payload.get("payload"), dict) else payload}
        action.setdefault("event", payload.get("event"))
        requirement_error = ctx.prepared_requirement_error(rec)
        if requirement_error:
            aid = str(rec.get("action_id"))
            ctx.store.mark_reconciled(
                aid, "done", f"superseded requirement: {requirement_error}")
            ctx.store.log_event({"type": "outbox.requirement_superseded",
                                 "at": ctx.now(), "action_id": aid,
                                 "reason": requirement_error})
            result = {"dispatched": False, "refused": True,
                      "reason": requirement_error, "action_id": aid}
            out.append(result)
            continue
        result = ctx.dispatch(action, reuse_action_id=rec.get("action_id"))
        result["action_id"] = rec.get("action_id")
        out.append(result)
    return out


def reconcile_uncertain(ctx: ReplayContext, probe=None) -> list[dict]:
    """Check each uncertain action against the remote side. Never resends.

    ``probe(record) -> dict`` returns ``{"found": bool, "sid"/"prompt_id"/
    "comment_id": ...}``. ``found`` marks it ``done``; not found (or no
    probe) marks it ``waiting_person`` so a human decides. The action is
    never re-issued from here.
    """
    results = []
    for rec in ctx.store.reconcile_queue():
        aid = str(rec.get("action_id") or "")
        ctx.store.mark_reconciling(aid)
        verdict = {"found": False, "detail": "no probe configured"}
        if probe is not None:
            try:
                verdict = probe(dict(rec)) or verdict
            except Exception as exc:  # noqa: BLE001  a failed probe waits for a person
                verdict = {"found": False,
                           "detail": f"probe failed: {type(exc).__name__}: {exc}"}
        if verdict.get("found"):
            ctx.store.mark_done(aid, sid=verdict.get("sid"),
                                prompt_id=verdict.get("prompt_id"),
                                comment_id=verdict.get("comment_id"))
            outcome = "done"
        else:
            ctx.store.mark_reconciled(
                aid, "waiting_person",
                verdict.get("detail") or "remote side did not confirm the action")
            outcome = "waiting_person"
        results.append({"action_id": aid, "outcome": outcome,
                        "detail": verdict.get("detail") or ""})
    return results


def collect_full_listing(source, thread: str, number: int, *,
                         max_pages: int):
    """The whole listing (``since_id=0``) as a :class:`CollectedBatch`.

    A rebuild needs the pages the walk returned, not only its rows: the
    interval claim is what distinguishes "the ids jump" from "a page is
    missing" (#130 QA P1-2).
    """
    walk = github_source.paged_batch(source, number, cursor_before=0,
                                     max_pages=max_pages, whole_listing=True)
    return batch_mod.CollectedBatch(
        thread, walk.rows, cursor_before=0,
        pages=list(getattr(walk, "pages", []) or []),
        complete=bool(getattr(walk, "pagination_complete", False)),
        contiguous=bool(getattr(walk, "contiguous", False)),
        reason=str(getattr(walk, "stop_reason", "") or ""))


def walk_complete(collected) -> bool:
    """Did the walk prove the whole listing, by both facts?

    The walk reached page 1, **and** the page intervals it read form one
    unbroken run from page 1. Reading only the first let a rebuild adopt a
    listing whose middle page came back empty (#130 QA P1-2).
    """
    return bool(collected.pagination_complete
                and queue_mod.contiguous_with(collected.observed_spans(),
                                              expect_from=1))


def refuse_incomplete(ctx: ReplayContext, out: dict, index: dict, thread: str,
                      number: int, cur: int, collected, budget: int,
                      reason: str, in_round: bool) -> dict:
    """One row, one pause, no cursor movement - and say why in the row."""
    ctx.pause_read(index, thread, number, cur, len(collected.rows), budget,
                   {"needs_person": 0, "read_paused": 0})
    ctx.append_needs_person(index, thread, {
        "comment_id": 0, "reason": "rebuild.incomplete[user]",
        "at": ctx.now(),
        "detail": (f"full rebuild could not read the listing "
                   f"(rows={len(collected.rows)}, "
                   f"missing_page={collected.missing_page()}, "
                   f"reason={collected.reason}); the cursor was not "
                   f"moved")})
    if in_round:
        # The round's write-back persists this index; saving here would just be
        # overwritten by it (#130 QA P0-2).
        ctx.block_cursor(thread)
    else:
        ctx.store.save_index(index)
    ctx.store.log_event({"type": "rebuild.incomplete", "at": ctx.now(),
                         "thread": thread, "issue": number,
                         "rows": len(collected.rows), "cursor": cur})
    out["reason"] = f"{reason}: the whole listing could not be read"
    return out


def rebuild_issue(ctx: ReplayContext, source, thread, reason: str, *,
                  collected=None, index: dict | None = None,
                  cursor: dict | None = None) -> dict:
    """Rebuild one thread from the full listing, **without moving the cursor**.

    The counter-example this exists for: a rebuild that advances the cursor
    before it has agreed that it read everything. A rebuild is a repair, and
    the one state a repair must never leave behind is "the cursor moved, the
    rows did not arrive" - that silently drops comments and nothing later
    notices.

    So the cursor is written **only** on the success path, and only after the
    rebuilt prefix is complete:

    * read the whole listing (``since_id=0``), not the unread prefix;
    * if the walk cannot claim it reached page 1, write one ``needs_person``
      row, pause the read, return ``{"ok": False}`` - and leave the cursor
      byte for byte as it was;
    * if it can, adopt the rebuilt rows as consumed and move the cursor to
      what was actually read.

    ``collected`` lets the caller pass the batch it already has, so a gap
    found mid-round costs no second walk of the same listing.

    ``index``/``cursor`` are the round's own copies. Passing them is not an
    optimisation: a round holds its index in memory and writes it once at
    the end, so a rebuild that loaded its own copy had every row it wrote
    (``needs_person``, ``read_paused``) overwritten by that final write -
    the pause existed in the event log and nowhere a reader looks, and the
    next round read the issue again (#130 QA P0-2). Without them this is a
    standalone repair that writes through, which is what the tests and the
    CLI use.
    """
    thread = str(thread or "")
    _repo, number = issuekey.split_key(thread)
    out = {"thread": thread, "issue": number, "ok": False, "reason": str(reason),
           "rows": 0, "cursor_before": None, "cursor_after": None}
    if number is None:
        out["reason"] = f"{reason}: no issue number in {thread!r}"
        return out
    in_round = index is not None
    index = index if index is not None else ctx.store.load_index()
    cursor = cursor if cursor is not None else ctx.store.load_cursor()
    legacy = str(number)
    cur = int(issuekey.read_both(cursor.get("issues") or {}, thread, legacy) or 0)
    out["cursor_before"] = cur
    budget = int((ctx.cfg.get("github") or {}).get("max_comment_pages") or 10)
    if collected is None:
        collected = collect_full_listing(source, thread, number,
                                         max_pages=budget)
    out["rows"] = len(collected.rows)
    if not walk_complete(collected):
        return refuse_incomplete(ctx, out, index, thread, number, cur,
                                 collected, budget, reason, in_round)
    cursor.setdefault("issues", {})[thread] = round_mod.consumed_prefix(
        cur, [int(row["id"]) for row in collected.rows])
    out["cursor_after"] = cursor["issues"][thread]
    if not in_round:
        ctx.store.save_cursor(cursor)
    ctx.store.log_event({"type": "rebuild.done", "at": ctx.now(),
                         "thread": thread, "issue": number,
                         "rows": len(collected.rows),
                         "cursor": out["cursor_after"]})
    out["ok"] = True
    return out
