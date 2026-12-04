"""Ledger timestamps, in the one shape every reader here compares against.

Why this is a module (ISS-193 边改边打扫): ``norm_dt`` carries a rule a caller
must not re-derive - the naive-time rule is the difference between "silently
skips 5% of the ledger" and "compares correctly" - so it belongs next to its
reason rather than in the middle of the consumer.

``date_of`` is **not** re-implemented here (QA cid 7396398292 P1-A): the state
module already owns that one-line bucket function, and a second copy is two
places to change one thing. It is re-exported so this module still reads as "the
timestamp helpers", while the definition stays single.
"""
from __future__ import annotations

from datetime import datetime

from .state import date_of

__all__ = ["date_of", "norm_dt"]


def norm_dt(value) -> datetime | None:
    """A ledger stamp as **naive local time**, or ``None`` when unreadable.

    About 5% of the ledger's rows carry ``+08:00``. Comparing an aware stamp to a
    naive one raises ``TypeError``, and ``pm_watch.parse_iso()`` accepts only four
    zone-less formats - it returns ``None`` for ``+08:00``, so a reader using it
    would silently miss those rows. That is worse than crashing: the case is
    never judged and nothing says so. Hence ``fromisoformat`` followed by
    dropping ``tzinfo``.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip()).replace(tzinfo=None)
    except ValueError:
        return None
