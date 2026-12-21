"""``cli resolve``: dismiss one ``needs_person`` entry under every key form.

Split out of ``cli.py`` for the reason ``worker.md`` §3.1 gives: the command is
one closed piece of logic that only needs ``(args, cfg, store)``, so it can live
in its own module instead of adding another hundred lines to the CLI host. The
flag surface still lives in ``cli.build_parser``; nothing here parses argv.

Exit codes differ from the rest of the CLI on purpose: **2 means "some keys were
not written"**, not "bad arguments" (argparse still uses 2 for that, and it
prints ``usage:``). 0 = at least one key newly resolved, 1 = nothing left to do
or nothing matched.
"""
from __future__ import annotations

import sys

from . import issuekey
from . import needs as needs_mod
from . import session_events
from . import store as store_mod


def resolve_keys(index: dict, number: int) -> list:
    """Every issue key that carries this issue number, legacy and qualified."""
    return [k for k in sorted((index.get("issues") or {}), key=str)
            if issuekey.issue_number(k) == number]


def resolve_rows(index: dict, keys, cid: int) -> dict:
    """``{key: [entries with this cid]}`` - only the keys that actually match."""
    out = {}
    for key in keys:
        rows = [entry for entry in
                ((index.get("issues") or {}).get(key) or {}).get("needs_person") or []
                if needs_mod.cid_of(entry) == cid]
        if rows:
            out[key] = rows
    return out


def run(args, cfg: dict, store) -> int:
    """Dismiss one entry.

    P4-2: the whole read-modify-write-readback runs inside ``engine.pid``
    (:meth:`Store.locked_write`). Before this, the command read the index, then
    read it again "right before the save" and hoped nothing happened in between;
    a round completing in that window wrote its own index and the dismissal was
    gone. The lock makes the window not exist, and the read-back inside the
    same lock proves the row landed.

    The save merges into the index **as read under the lock**, so ``issues``,
    ``assignments``, ``routes`` and ``cursor`` keep whatever the round last
    wrote -- this command adds the side-table row and changes nothing else.
    """
    cid = int(args.comment)
    state = getattr(args, "state", None) or needs_mod.RESOLVED
    number = issuekey.issue_number(getattr(args, "issue", ""))
    if number is None:
        print(f"resolve: cannot read an issue number from {args.issue!r}", file=sys.stderr)
        return 1

    try:
        outcome, back = store.locked_write(
            lambda index: _apply(index, args, number, cid, state))
    except store_mod.IndexRefused as exc:
        print(f"resolve: {exc}", file=sys.stderr)
        return 4
    except OSError as exc:
        # The save itself failed inside the lock: the atomic rename never
        # happened, so the file is exactly as it was. Report it as "some keys
        # were not written", which is what exit 2 means here. The keys come from
        # a fresh read because the mutation result did not survive the raise.
        keys = resolve_keys(store.load_index(), number)
        store.log_event({"type": "needs_person.resolve_failed",
                         "at": session_events.now_iso(), "issue": number,
                         "comment_id": cid, "keys": keys,
                         "error": f"{type(exc).__name__}: {exc}"})
        print(f"resolve {cid}: {len(keys)} failed "
              f"(keys: {', '.join(keys)}): {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 2
    return _report(store, outcome, back, args, number, cid, state)


def _apply(index: dict, args, number: int, cid: int, state: str) -> dict:
    """Mutate ``index`` in place inside the lock; return the outcome.

    One read, one decision, one write: the pre-check and the mutation see the
    same bytes because nothing else can write between them.
    """
    keys = resolve_keys(index, number)
    if not keys:
        return {"kind": "no-issue",
                "known": sorted((index.get("issues") or {}), key=str)}
    matched = resolve_rows(index, keys, cid)
    if not matched:
        return {"kind": "no-entry",
                "known": sorted({needs_mod.cid_of(e) for k in keys
                                 for e in ((index.get("issues") or {}).get(k) or {})
                                 .get("needs_person") or []})}
    # W/A count KEYS, M counts ROWS - the same number in one line means two
    # different things here, so never mix them up. The planned/already split is
    # decided by ``needs.mark`` itself on a scratch copy, so "is this key
    # dismissed" has exactly one definition. Only real rows go into the copy: a
    # damaged value reads as open and must not block the dismissal.
    existing = needs_mod.marks(index)
    scratch = {needs_mod.MARKS: {k: dict(v) for k, v in existing.items()
                                 if isinstance(v, dict)}}
    planned, already = [], []
    for key, _rows in matched.items():
        count = len(matched.get(key) or [])
        got = needs_mod.mark(
            scratch, key, cid, state=state, by=str(args.by or ""),
            reason=str((matched.get(key) or [{}])[0].get("reason") or ""),
            by_comment=getattr(args, "comment_ref", None),
            superseded_by=(str(getattr(args, "note", "") or "")
                           if state == needs_mod.SUPERSEDED else None),
            entries=count)
        (planned if got["changed"] else already).append((key, count))
    side = {}
    for key, _count in planned:
        built = needs_mod.stored_row(scratch, key, cid)
        if built is not None:
            side[needs_mod.entry_key(key, cid)] = built
    if side:
        needs_mod.merge_into_side(index, side)
    return {"kind": "done", "planned": planned, "already": already,
            "side": sorted(side)}


def _verified(outcome: dict, back: dict, cid: int) -> tuple[list, list]:
    """``(written, failed)`` from the **read-back**, not from what was intended.

    The old code checked ``side`` (what it meant to write) and then consulted a
    second read; a save that silently dropped the row passed the first check and
    only the second could catch it. Reading the disk copy once, inside the same
    lock, makes the question single: is the row there or not.
    """
    stored = needs_mod.marks(back)
    written, failed = [], []
    for key, count in outcome.get("planned") or []:
        (written if needs_mod.entry_key(key, cid) in stored else failed).append(
            (key, count))
    return written, failed


def _report(store, outcome: dict, back: dict, args, number: int, cid: int,
            state: str) -> int:
    """Render the outcome; the write (if any) already happened under the lock."""
    kind = outcome["kind"]
    if kind == "no-issue":
        known = ", ".join(outcome["known"]) or "(none)"
        print(f"resolve: no issue #{number} in the index; keys present: {known}",
              file=sys.stderr)
        return 1
    if kind == "no-entry":
        print(f"resolve: comment {cid} is not a needs_person entry of #{number}; "
              f"comment ids present: {outcome['known']}", file=sys.stderr)
        return 1
    planned, already = outcome["planned"], outcome["already"]
    written, failed = _verified(outcome, back, cid)
    if failed:
        store.log_event({"type": "needs_person.resolve_failed",
                         "at": session_events.now_iso(), "issue": number,
                         "comment_id": cid, "keys": [k for k, _n in failed],
                         "error": "read-back did not find the side-table row"})
        print(f"resolve {cid}: {len(failed)} failed "
              f"(keys: {', '.join(k for k, _n in failed)}): "
              f"row missing after save", file=sys.stderr)
        return 2
    if written:
        folded = sum(count for _key, count in written)
        stored = needs_mod.marks(back)
        first = stored.get(needs_mod.entry_key(written[0][0], cid))
        first = first if isinstance(first, dict) else {}
        store.log_event({"type": f"needs_person.{state}", "at": session_events.now_iso(),
                         "issue": number, "comment_id": cid,
                         "reason": first.get("reason") or "",
                         "by": str(args.by or ""),
                         "by_comment": first.get("by_comment"),
                         "superseded_by": first.get("superseded_by"),
                         "keys": [key for key, _n in written], "entries": folded,
                         "already": [key for key, _n in already],
                         "entries_skipped": sum(count for _key, count in already)})
        print(f"resolve {cid}: {len(written) + len(already)} keys: "
              f"{len(already)} already, {len(written)} newly {state} "
              f"({folded} entries folded)")
        return 0
    row = {}
    if already:
        got = needs_mod.marks(back).get(needs_mod.entry_key(already[0][0], cid))
        row = got if isinstance(got, dict) else {}
    print(f"already {state} {cid} under all {len(already)} keys "
          f"(at {row.get('at')}, by {row.get('by')})", file=sys.stderr)
    return 1
