"""Which project a bare issue number belongs to (#177, #178, moved out in #181).

Why a module of its own
-----------------------
Two pages ask the same question about the same two files: the overview's held
count and the per-project grouping both need 「这张没有 thread 的单属于哪个项目」.
``labels.json`` is keyed by issue number alone, so the answer can only come from
``index.json``'s ``assignments`` and ``issues`` tables — and a second join written
beside the first is how two pages start attributing one number differently
(QA cid 7382519374 P0-1).

It lives here rather than in :mod:`super_agent.workbench_ui_overview` because
that module was over the 300-line target and #181 had to change it: a pure
function that reads no host state belongs in its own module, and both callers now
import one implementation.

**An unreadable document answers ``None``, never ``[]``.** An empty map would
turn every held ticket into an unattributed one, and 「归属不了」 would read as a
fact instead of as the failed read it is.
"""
from __future__ import annotations

from . import issuekey


def from_document(index_doc: dict) -> dict[int, set[str]] | None:
    """``issue number -> repositories`` from one ``index.json`` document.

    ``index_doc`` is :func:`super_agent.workbench_index.document`'s answer; an
    unreadable one returns ``None``.
    """
    if not index_doc.get("ok"):
        return None
    from . import workbench_index as index_mod

    out: dict[int, set[str]] = {}
    for name in ("assignments", "issues"):
        records, _problem = index_mod.table(index_doc["raw"], name)
        values = (index_mod.records(records or {}) if name == "assignments"
                  else [{"thread": key} for key in (records or {})])
        absorb(out, [rec.get("thread") for rec in values])
    return out


def from_ledger(book: dict, index: dict) -> dict[int, set[str]] | None:
    """The same join for a caller that already holds the ledger rows.

    ``book`` is the assignment ledger's answer (``{"ok", "records", …}``);
    ``index`` is the raw ``index.json`` document. A ledger that could not be read
    answers ``None`` for the same reason :func:`from_document` does.
    """
    if not book["ok"]:
        return None
    out: dict[int, set[str]] = {}
    absorb(out, [rec.get("thread") for rec in book["records"]])
    for key in _issue_keys(index):
        absorb(out, [key])
    return out


def absorb(out: dict[int, set[str]], threads) -> None:
    """Add each thread's repository half under its issue number."""
    for thread in threads:
        repo, number = issuekey.split_key(thread)
        if repo and number is not None:
            out.setdefault(number, set()).add(repo.lower())


def _issue_keys(index: dict) -> list[str]:
    """The ``issues`` table's keys, or nothing when it is absent or malformed."""
    from . import workbench_index as index_mod

    table, _problem = index_mod.table(index.get("raw") or {}, "issues")
    if not isinstance(table, dict):
        return []
    return [str(key) for key in table]


__all__ = ["absorb", "from_document", "from_ledger"]
