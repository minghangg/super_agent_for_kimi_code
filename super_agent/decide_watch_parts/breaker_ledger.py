"""Every notice the breaker drops leaves one row behind (#163).

The breaker is deliberate: a thread's 21st notice of the day is not worth
another interruption, and 停发至次日 0 点 is the design. What was *not*
deliberate is that a dropped notice left no trace at all. It never reached
``pending`` (that dict holds live reminders), ``stats["undelivered"]`` means
"retries exhausted" and stayed at 0, and ``delivery_undelivered.log`` was never
written. On 2026-11-29 a breaker held #81's M3 notice for 203 minutes and the
only record of it was the supervisor's memory.

So a dropped row is appended to ``delivery_undelivered.log`` -- the file the
front page already reads -- with ``reason="breaker"`` in the row. The log is
append-only and that is what makes it a record rather than a queue.

Two properties the writer must keep, both of them easy to lose:

* **the reader must skip these rows.** ``retry_undelivered`` sends every row it
  finds; "log the drop" must not become "send it anyway", because the ticket's
  boundary is 留痕 not 恢复. :func:`is_breaker_row` is what the reader uses.
* **the row must not stall the reader's offset.** ``retry_undelivered`` breaks
  at the first row whose ``enqueued_ts`` is not older than the current tick (a
  row enqueued this tick is left for the next round). A breaker row carrying
  the tick's own timestamp would therefore be re-read and re-broken forever and
  every genuine row behind it would never be retried. The row writes
  ``enqueued_ts: 0`` for exactly that reason -- see
  :func:`super_agent.decide_watch._undelivered_ts`, which honours an explicit
  zero instead of falling back to ``t``.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

#: The marker in the row. Not ``"undelivered"`` and not a new file: the page
#: already streams this log, and one file with a reason is easier to read than
#: two files that can disagree.
REASON = "breaker"


def row(rec: dict, now: float) -> dict:
    """One log line for one dropped notice.

    The flat keys are the ones the ticket asks to be able to trace a notice by
    (``at``/``key``/``cid``/``assignment_id``); ``rec`` keeps the fields the page
    and any future consumer already read. ``key`` is ``repo#issue`` -- the same
    grouping key the breaker counts on, so a reader can join the two.

    ``enqueued_ts: 0`` is load-bearing (see the module docstring): it tells the
    retry reader "this row belongs to nobody's this tick", so the reader walks
    past it instead of stopping on it.
    """
    keep = ("v", "project", "repo", "issue", "worker_name", "worker_session",
            "pm_key", "kind", "evidence", "ledger_line", "detected_ts", "dl_id",
            "assignment_id")
    out = {"t": now, "enqueued_ts": 0, "reason": REASON,
           "at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
           "key": f"{rec.get('repo') or ''}#{rec.get('issue')}",
           "cid": _cid_of(rec.get("evidence")),
           "assignment_id": rec.get("assignment_id") or "",
           "rec": {key: rec.get(key) for key in keep if key in rec}}
    return out


def _cid_of(evidence) -> str:
    """``cid:7012345678;title:…`` -> ``7012345678``; anything else stays empty.

    The note format is fixed by ``issue_cli.cmd_comment``:
    ``cid:<digits>[;title:<first line>]``. The digits stop at the first ``;``,
    and a non-numeric tail (``cid:drop-0`` in a self-test) is **not** a cid --
    writing it as one would put a value in a field that means "GitHub comment id"
    and make every later lookup miss. A row without a cid is a real case and must
    read as「无 cid」.
    """
    text = str(evidence or "")
    head, sep, rest = text.partition(":")
    if not sep or head != "cid":
        return ""
    digits = rest.split(";", 1)[0].strip()
    return digits if digits.isdigit() else ""


def append(path: Path, rec: dict, now: float) -> bool:
    """Append the row; ``False`` means the write failed.

    Failure is returned rather than raised: the caller is inside the delivery
    decision, and letting an OSError out would abort the tick before
    ``save_delivery_state`` runs. The caller counts the drop in ``stats`` first,
    so a failed write still leaves the page showing a non-zero number -- the
    caller also logs the failure, which is why this is not a silent fallback.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row(rec, now), ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def track(path: Path, rec: dict, now: float, *, bump, log) -> bool:
    """Count the drop, then append its row. ``False`` means the append failed.

    Both seams are injected rather than imported: the counter lives in the
    host's ``stats`` and the failure line goes to the host's delivery log, and a
    part that reached for either itself would become a second owner of both.

    **Count first, write second.** A write that fails still leaves the number
    non-zero, so the page says "something was dropped" even when the row is
    missing -- the direction that cannot hide a loss. The failure is also logged;
    it is not a silent fallback.

    Not raised: the caller sits inside the delivery decision, and an OSError
    escaping would abort the tick before ``save_delivery_state`` runs, turning a
    lost log line into a re-run of the same ledger rows.
    """
    bump()
    if append(path, rec, now):
        return True
    log(f"熔断留痕写失败（计数已 +1，日志缺一行）：{rec.get('evidence')}")
    return False


def is_breaker_row(item) -> bool:
    """Is this parsed log line a record of a drop (as opposed to a retry)?"""
    return isinstance(item, dict) and item.get("reason") == REASON
