"""Ledger timestamps, in the one shape every reader here compares against.

Why this is a module (ISS-193 边改边打扫): two functions, both pure, and both
carrying a rule that a caller must not re-derive. The naive-time rule in
particular is the difference between "silently skips 5% of the ledger" and
"compares correctly" - a rule that belongs next to its reason, not in the middle
of the consumer.
"""
from __future__ import annotations

from datetime import datetime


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


def date_of(ts: float) -> str:
    """The ``YYYY-MM-DD`` bucket a stamp belongs to."""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
