"""The person-facing status report: what still needs a person, and why.

Why this module exists (P4-7 后续队列): ``Engine.status`` was a pure read of
``index.json`` and ``outbox_state.json`` that happened to live on the engine.
It needs no host state at all - only the store and the mode - so it belongs
beside the replay it labels, and out of ``engine.py``.

Three properties the report keeps, and each has a counter-example:

* **read-only** - it sorts, filters and labels; it writes nothing back to the
  index. ``status`` is called from ``brief`` and ``reporter`` on every render.
* **``outbox`` is additive** - the plain ``status`` printed shape does not
  change when the outbox layer is asked for; ``waiting_person``/``uncertain``
  were invisible here before, so a brief that pointed at ``status`` for them
  named a command that returned nothing.
* **two timestamps, never one** - ``entry_at`` belongs to the triage row and
  ``replay`` rewrites it; ``resolved_at`` is the side-table time and is what
  any report about the dismissal must use.
"""
from __future__ import annotations

from .. import issuekey, needs


def status(store, *, mode: str, outbox: bool = False,
           all: bool = False) -> dict:
    """Items that need a person. ``outbox=True`` adds the outbox layer.

    ``index.json`` holds triage results; ``outbox_state.json`` holds actions
    that are still unfinished. ``outbox`` defaults to False so the printed
    shape of plain ``status`` does not change.

    ``all=True`` drops the dismissal filter and tags each index item with
    the dismissal audit (``state``/``entry_at``/``resolved_at``/...). The
    extra keys only exist on that path, and only in the returned dict -
    nothing is written back to the index.
    """
    index = store.load_index()
    counters = store.load_counters()
    items = []
    for issue_key, rec in sorted((index.get("issues") or {}).items(),
                                 key=lambda kv: issuekey.issue_number(kv[0]) or 0):
        for entry in rec.get("needs_person") or []:
            if not all and not needs.is_open(index, issue_key, entry):
                continue
            item = {"issue": issue_key, "comment_id": entry.get("comment_id"),
                    "reason": entry.get("reason"), "at": entry.get("at"),
                    "source": "index", "action_id": None}
            if all:
                row = needs.stored_row(index, issue_key, entry)
                if row is not None:
                    item.update({
                        "state": row.get("state"),
                        "entry_at": entry.get("at"),
                        "resolved_at": row.get("at"),
                        "resolved_by": row.get("by"),
                        "resolved_by_comment": row.get("by_comment"),
                        "superseded_by": row.get("superseded_by"),
                        "entries": row.get("entries")})
            items.append(item)
    if outbox:
        for aid, rec in sorted(store.unfinished_outbox().items()):
            row_status = str(rec.get("status") or "")
            if row_status not in ("waiting_person", "uncertain"):
                continue
            items.append({"issue": rec.get("issue"), "comment_id": None,
                          "reason": rec.get("reason"), "at": rec.get("updated_at"),
                          "source": "outbox", "action_id": aid,
                          "status": row_status})
    return {"external_actions": int(counters.get("external_actions") or 0),
            "mode": mode, "items": items}
