"""Which unbuilt envelopes are defects, and where their record goes (#165 §3).

The user rejected the first version's rule - "three unknowns in a row shouts" -
because most ``envelope.unknown`` rows were ordinary dispatches: the mean
interval between them is a handful of comments, so a count-based threshold fires
on the healthy path and produces the message storm the rule exists to avoid.

The rule here is **coverage**, not frequency. Every ``--do`` × role cell answers
one of four things (:mod:`super_agent.envelope_actions`), and only two of them are
loud:

* ``not_needed`` - the action never had an envelope (``接单``/``交接*``/
  ``已归档``). Quiet: this is the receipt path.
* a declared type that did not arrive, or a genuinely forbidden action -
  **one line each**, deduped by ``do + role`` so the same defect stops at one.

A defect is written to ``envelope_unknown.log`` (not ``monitor.log``: that file
is the supervisor's patrol log, and mixing this in makes a patrol read noise) and
counted in ``stats.envelope_mismatch`` so the front page can show it, the same
shape #163 gave ``breaker_dropped``.

Nothing here decides a type or reads a comment body: it takes the facts the
envelope layer already produced and applies the loud/quiet rule.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import envelope_actions as actions

#: The log's file name. It sits beside ``delivery_watch_state.json`` so a person
#: looks in one directory; the owner of that directory is the caller's to pass.
LOG_NAME = "envelope_unknown.log"

#: The state key the front page reads, beside ``breaker_dropped`` (#163).
STATS_KEY = "envelope_mismatch"


def expected_type(who: str, action: str) -> str:
    """The type the table declares for this title, or ``""``."""
    return str(actions.classify(who, action).get("type") or "")


def is_loud(who: str, action: str, actual_type: str) -> bool:
    """Should this unbuilt envelope be recorded? ``False`` for the quiet path.

    ``actual_type`` non-empty means the envelope *was* built - something else
    already owns this line - so there is nothing to report.
    """
    return bool(actions.mismatch_reason(who, action, actual_type))


def row(*, at: str, repo: str, issue, cid, who: str, action: str,
        actual_type: str = "") -> dict:
    """One log line: the five facts §3 names, plus the type that was expected."""
    info = actions.classify(who, action)
    return {"at": at, "repo": str(repo or ""),
            "issue": int(issue) if str(issue).isdigit() else issue,
            "cid": int(cid), "do": str(action or ""),
            "who_role": info["role"] or "?",
            "expected_type": str(info.get("type") or ""),
            "kind": info["kind"],
            "reason": actions.mismatch_reason(who, action, actual_type),
            "dedup": actions.mismatch_key(who, action)}


def seen(keys, who: str, action: str) -> bool:
    """Has this ``do + role`` pair already been reported?

    ``keys`` is an iterable of dedup keys (typically the state's own set). One
    defect, one line: §3's 6d asks for exactly this, and the second copy of the
    same defect is not new information.
    """
    return actions.mismatch_key(who, action) in set(keys or ())


def today_rows(path) -> list:
    """Every row already written, oldest first. A missing file is no rows."""
    target = Path(path)
    if not target.is_file():
        return []
    rows = []
    try:
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                text = raw.strip()
                if not text:
                    continue
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    rows.append(item)
    except OSError:
        return []
    return rows


def should_record(path, row: dict) -> bool:
    """Is this mismatch new? ``False`` when the same ``do + role`` is logged.

    Dedup is read off the log rather than kept in a second keyset: the log is
    already the record, and two copies of the same fact start disagreeing the
    first time one of them fails to save. The window is the whole log on
    purpose - #165 §3 6d asks "the same defect shouts once", not "once a day",
    and a defect that recurs tomorrow is still the same defect.
    """
    key = str(row.get("dedup") or "")
    if not key:
        return False
    return not any(str(item.get("dedup") or "") == key
                   for item in today_rows(path))


def count_today(path, day: str):
    """Rows written on ``day`` (``YYYY-MM-DD`` prefix of ``at``); ``None`` if unreadable.

    ``None`` rather than ``0`` when the file cannot be read: the front page must
    say 「读不出」 instead of an all-clear (fail_loud §2.3, #163's rule).
    """
    target = Path(path)
    if not target.exists():
        return 0                      # 「还没有缺口」与「文件还没建」是同一件事
    if not target.is_file():
        return None                   # 存在但不是文件：读不出，不是 0
    try:
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            return sum(1 for raw in fh
                       if raw.lstrip().startswith("{")
                       and f'"{day}T' in raw)
    except OSError:
        return None


def append(path, row: dict) -> str:
    """Append one JSON line; return ``""`` on success or a problem string.

    A failure here must not swallow the run: the caller turns the returned
    string into an event, so "the log could not be written" is visible instead
    of looking like "there was nothing to write" (fail_loud §2.3).
    """
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


def bump(stats: dict) -> None:
    """Increment ``stats["envelope_mismatch"]`` in place.

    Kept here rather than in ``decide_watch`` because the engine writes this
    counter and the watcher only reads it; the shape (an int under ``stats``)
    is the one #163 established, and duplicating the increment would let the two
    sides disagree about the key.
    """
    if not isinstance(stats, dict):
        return
    stats[STATS_KEY] = int(stats.get(STATS_KEY) or 0) + 1


def count(state: dict):
    """Today's mismatch count from a parsed state file, or ``None`` if unknown."""
    stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
    value = stats.get(STATS_KEY)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def untrusted_value(state: dict):
    """``(value, problem)`` for this counter: ``None`` is 「读不出」，不是 0.

    Deliberately the same shape :func:`delivery_counters.dropped_in_file` gives
    ``breaker_dropped`` (#163): a page that prints 0 for an unread counter is
    the "all clear nobody measured" this repository treats as the defect.
    """
    stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
    if STATS_KEY not in stats:
        return None, "state 里没有 envelope_mismatch 字段（该文件早于 #165）"
    return count(state), ""


def tick(st: dict, now: float, *, paths, stats, date_of, log=None) -> str:
    """One tick's share of the #165 counter: fold today's log into ``stats``.

    Called from ``decide_watch.delivery_tick`` because the watcher owns the
    state file. Everything it needs is injected (``paths``, ``stats``,
    ``date_of``, ``log``), so this module never imports the watcher - the
    watcher imports this.

    Returns ``""`` when the count landed, or the problem string. Every failure
    is reported, never swallowed (fail_loud §2.3): a counter that silently
    stops moving looks exactly like a deployment with no defects.
    """
    try:
        resolved = paths()
        state_path = resolved["state"]
        log_path = resolved.get("envelope_unknown") or (
            Path(state_path).parent / LOG_NAME)
    except (RuntimeError, AttributeError, KeyError, TypeError) as exc:
        problem = f"delivery 路径未注入：{type(exc).__name__}: {exc}"
    else:
        problem = publish(state_path, log_path, date_of(now))
    if problem:
        if log is not None:
            log(f"envelope_mismatch 未落盘：{problem}")
        stats(stats, now)["envelope_mismatch"] = None
        return problem
    return ""


def publish(stats_path, log_path, day: str) -> str:
    """Write today's mismatch count into the watcher's state; ``""`` or a problem.

    One writer per file: the engine appends to the log, this leg folds the
    number into ``delivery_watch_state.json``, and the page reads it from there.
    The count is computed from the log rather than kept in a second counter,
    because a counter and a log drift the first time one save fails.

    A log that cannot be read is ``None`` - 「读不出」 - never 0: the page must
    show UNKNOWN, the same rule #163 gave ``breaker_dropped`` (fail_loud §2.3).
    """
    from .decide_watch_parts import state as state_part

    try:
        value = count_today(log_path, day)
    except OSError:
        value = None
    state_part.bind(state_path=lambda: Path(stats_path),
                    log=lambda _m: None, set_write_failed=lambda _v: None)
    st = state_part.load()
    stats = st.get("stats") if isinstance(st.get("stats"), dict) else {}
    if str(stats.get("date") or "") != day:
        # ``decide_watch.stats_roll`` owns the day roll for every other counter;
        # this key follows the same date so "today's count" never describes
        # yesterday. The roll already ran this tick, so the date matches unless
        # the state file predates the key.
        stats = {"date": day, STATS_KEY: value}
    else:
        stats[STATS_KEY] = value
    st["stats"] = stats
    if not state_part.save(st):
        return "delivery_watch_state.json 写不进去（envelope_mismatch 未落盘）"
    return ""


__all__ = ["LOG_NAME", "STATS_KEY", "append", "bump", "count", "count_today",
           "expected_type", "is_loud", "publish", "row", "should_record",
           "tick", "today_rows", "untrusted_value"]
