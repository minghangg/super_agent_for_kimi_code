"""``cursor.json``: what stops the engine from re-reading every comment.

Split out of ``store`` (#213) so the guard that decides "can this cursor be
trusted" is readable on its own: it is the only thing between a live engine and
a full re-scan of every issue's history, and a re-scan turns every verdict
written before session keys existed into ``unverified``.

Everything here is a plain function over the cursor path and the index, so it
can be tested without a ``Store`` and cannot reach into one. ``Store`` keeps the
thin forwarders a caller already uses.
"""
from __future__ import annotations

from pathlib import Path

from . import issuekey


def read_issues(cursor_path: Path) -> tuple[dict, str]:
    """``(issues, error)`` with ``error`` naming why the file is unusable."""
    path = Path(cursor_path)
    if not path.is_file():
        return {}, f"{path} is missing"
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{path} is unreadable ({type(exc).__name__}: {exc})"
    if not isinstance(data, dict):
        return {}, f"{path} is not a JSON object"
    issues = data.get("issues")
    if not isinstance(issues, dict):
        return {}, f"{path} has no 'issues' object"
    return issues, ""


def issues_with_comments(index: dict) -> int:
    """Index issues that have read at least one comment.

    ``comments_seen`` is written by the round itself, so it says "this thread
    was read", which is exactly the state a lost cursor would replay.
    """
    count = 0
    for rec in (index.get("issues") or {}).values():
        if not isinstance(rec, dict):
            continue
        if _seen(rec) > 0:
            count += 1
    return count


def gaps(cursor_issues: dict, index: dict) -> list[str]:
    """Index threads that read a comment but have no cursor entry.

    Both key forms are honoured (``issuekey.read_both``): a legacy numeric entry
    is still a cursor. Presence, not value, is the question - a ``0`` is where a
    fresh issue starts.
    """
    missing: list[str] = []
    for key, rec in (index.get("issues") or {}).items():
        if not isinstance(rec, dict):
            continue
        if _seen(rec) <= 0:
            continue
        _repo, number = issuekey.split_key(key)
        legacy = str(number) if number is not None else None
        if issuekey.read_both(cursor_issues, str(key), legacy) is None:
            missing.append(str(key))
    return missing


def _seen(rec: dict) -> int:
    try:
        return int(rec.get("comments_seen") or 0)
    except (TypeError, ValueError):
        return 0


def problem(cursor_path: Path, index: dict) -> str:
    """Why the cursor cannot be trusted, or ``""`` when it can.

    Three states, and only the first is fine:

    * the file parses and ``issues`` is a non-empty object - fine;
    * the file is missing or unreadable, and **no issue in the index has ever
      processed a comment** - fine. There is nothing to re-read, which covers a
      fresh install and a tracked issue with no comment yet;
    * anything else - missing/unreadable beside an index that has processed
      comments, or an empty ``issues`` object beside such an index - refused.

    ``comments_seen`` decides, not the number of index rows (see #87): a new
    issue with no comments is not lost data. A per-issue value of ``0`` is
    likewise fine; this asks "is the file trustworthy", never "is every value
    positive".

    **One issue with no entry is a gap, not a file-level loss.** ``replay
    --issue <n>`` rebuilds one thread and writes one cursor entry; with only
    the file-level checks, that entry made the whole cursor look trustworthy
    while every other issue still had none (#87 P0-2).
    """
    issues, error = read_issues(cursor_path)
    if not error and issues:
        missing = gaps(issues, index)
        if not missing:
            return ""
        shown = ", ".join(sorted(missing)[:5])
        more = "" if len(missing) <= 5 else f" (+{len(missing) - 5} more)"
        return (f"cursor has no entry for {len(missing)} issue(s) that "
                f"already processed comments: {shown}{more}. replay --issue "
                "rebuilds one thread at a time, so run it for every issue "
                "listed here; a round started now would re-read their whole "
                "history and turn old verdicts into unverified rows")
    processed = issues_with_comments(index)
    if not processed:
        return ""
    if error:
        return (f"cursor {error}, but index.json records {processed} "
                "issue(s) that already processed comments: continuing "
                "would re-read their whole history and turn old verdicts "
                "into unverified rows")
    return (f"cursor has no issue entries, but index.json records "
            f"{processed} issue(s) that already processed comments: the "
            "file was emptied or replaced, so their history would be "
            "re-read")


def load(cursor_path: Path) -> dict:
    """The cursor as a dict, or the empty skeleton when it cannot be parsed."""
    import json

    try:
        data = json.loads(Path(cursor_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "issues": {}}
    if not isinstance(data, dict):
        return {"version": 1, "issues": {}}
    data.setdefault("version", 1)
    data.setdefault("issues", {})
    return data


__all__ = ["gaps", "issues_with_comments", "load", "problem", "read_issues"]
