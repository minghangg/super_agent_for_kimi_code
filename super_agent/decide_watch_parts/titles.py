"""Reading a ledger note's title, and judging whether it claims a delivery.

Why this is a module (ISS-193 边改边打扫): both functions are pure, both are
about the same subject - what a ledger row's ``title:`` field means - and the
second one carries a quota rule that must stay explainable next to the parser it
agrees with (``markers``). Sitting them in the consumer put that reasoning three
thousand lines from the code that reads the count.
"""
from __future__ import annotations

from .. import markers


def title_of(note: str) -> str | None:
    """The comment's first line, carried in the ledger note (ISS-99).

    ``None`` means the row predates the title field. That is **not** the same as
    an empty title: a row with no title cannot be judged, and judging it anyway
    is how a probe spends quota. The caller skips it and counts ``no_title``.

    Format written by ``issue_cli.cmd_comment``::

        cid:7012345678;title:[wk-…]-[完工]-[pm]-[lwa]-[701234]
    """
    if not note.startswith("cid:"):
        return None
    _, sep, rest = note.partition(";title:")
    if not sep:
        return None
    return rest.strip()


def is_real_delivery(title: str) -> bool:
    """Does this first line claim a delivery that should spend quota?

    Four conditions, all structural (ISS-99):

    * the line parses as a five-part title -- a bare ``[WK:x]`` legacy line has
      no action, so it cannot say "I delivered" on purpose;
    * ``who`` names a **session key**, not a bare role prefix -- ``[SC]-[完工]-…``
      carries no name, so the delivery it claims can match no assignment. The
      engine already refuses such a line (``_five_leaf``); counting it here
      would spend quota on a reminder nobody can act on, and the two parsers
      would disagree about the same comment;
    * the action is in the whitelist -- a typo means "no notification", which is
      the safe direction;
    * the action is not ``调试`` -- that one exists precisely so a probe does not
      have to pretend to be a delivery.

    ``No Notify`` does **not** disqualify a delivery: a worker may deliver
    without asking anyone to be paged, and the quota is about the reminder the
    watcher would send, not about the comment.

    ``接单`` is the exception, by the user's 2026-11-20 ruling: acknowledging a
    job notifies nobody but must leave a state the dispatcher can look up. It
    therefore records and stays greppable, and spends no quota -- the same
    treatment ``调试`` gets, for the same reason (nothing for a person to act
    on). Spending quota on it would let routine acknowledgements push real
    deliveries past the daily cap.
    """
    five = markers.parse_five(title)
    if five is None:
        return False
    if not five.get("action_ok"):
        return False
    if not markers.is_session_key_name(five["who"]):
        return False
    return five["do"] not in markers.QUIET_ACTIONS
