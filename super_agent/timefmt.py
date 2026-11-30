"""Display-side time zone conversion: UTC in storage, local on screen (#144).

Every timestamp this engine writes is UTC ISO (``Z`` or ``+00:00``) and stays
that way. Storage must not move to ``+08:00``: an ISO string carrying an offset
cannot be compared as text, so a lexical window check would silently be wrong by
eight hours. This module therefore has exactly one job - turn a stored UTC
string into a short local string **for printing** - and nothing here is ever
written back.

Two deliberate behaviours:

* a timestamp that will not parse is returned unchanged. A page that dies
  because one row has a bad ``at`` value loses every other row too; the bad row
  is visible as itself, which is the honest answer.
* an unknown zone name raises :class:`TimefmtError`. That is a configuration
  fault, not a display fault, and ``config.validate`` refuses it before a page
  is ever built, so this raise is the second line of defence rather than the
  first.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: What a deployment shows when it configures nothing.
DEFAULT_TZ = "Asia/Shanghai"

#: Short form: month-day and minute are what a person reads off a row.
SHORT_FMT = "%m-%d %H:%M"


class TimefmtError(ValueError):
    """The configured display zone is not a zone this machine knows."""


def zone(tz: str | None = None) -> ZoneInfo:
    """Resolve a zone name, refusing an unknown one instead of guessing."""
    name = str(tz or DEFAULT_TZ)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise TimefmtError(
            f"display_tz {name!r} is not a zone this machine knows: {exc}"
        ) from exc


def local(ts, tz: str | None = None, fmt: str = SHORT_FMT) -> str:
    """Stored UTC ISO -> local short string; a value that will not parse stays.

    A timestamp with no offset is read as UTC, not as machine-local time: every
    writer in this engine stamps UTC, so assuming the same here is the only
    reading that stays consistent with the stored data.
    """
    text = str(ts or "")
    if not text:
        return ""
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(zone(tz)).strftime(fmt)


def instant(ts) -> datetime | None:
    """Stored ISO -> aware UTC instant, or ``None`` when it will not parse.

    Comparisons need instants, not text: the engine writes ``+00:00`` and older
    rows carry ``+08:00``, and those two do not sort chronologically as strings
    (#152 硬判据 2). This is the parsing half of :func:`local` with the display
    half removed, so a caller that only compares never pays for a zone lookup.

    A value with no offset is read as UTC for the same reason :func:`local`
    does it: every writer in this engine stamps UTC.
    """
    text = str(ts or "")
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def epoch(ts, tz: str | None = None, fmt: str = SHORT_FMT) -> str:
    """Epoch seconds -> local short string; unusable values become ``""``.

    An epoch is already absolute, so this is the same conversion as
    :func:`local` for the other shape the engine stores (``time.time()``).
    """
    if ts is None or ts == "" or isinstance(ts, bool):
        return ""
    try:
        stamp = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return stamp.astimezone(zone(tz)).strftime(fmt)


def now(tz: str | None = None, fmt: str = "%H:%M") -> str:
    """The current instant, printed in the display zone.

    A line stamped with this must not also carry a stored UTC string: one line
    with two zones is exactly the confusion #144 exists to remove.
    """
    return datetime.now(timezone.utc).astimezone(zone(tz)).strftime(fmt)
