"""Read-only Reporter: first screen "what needs me", second screen statistics.

One rule decides the whole page: **an unknown source is shown as unknown, never
as "no action needed"**. The store's readers cannot carry that weight -
``load_index`` / ``load_outbox_state`` silently return an empty skeleton for a
damaged file, and ``health.read`` returns ``{}`` for both "missing" and
"corrupt". So :func:`probe_source_health` looks at the files themselves
(``is_file`` plus a strict parse plus an explicit structure check) and only a
positive answer from it lets the page print ``无需行动``.

Dismissal is not re-implemented here: the index list comes from
``engine.status(all=False)``, whose filter is ``needs.is_open``. One narrow gap
is closed on top of it, additively, in :func:`_index_items`.

``render`` is a pure function of the report (no I/O, no clock); everything that
is read is read in :func:`collect`. Nothing in this module writes: no
assignment, no issue, no index/outbox/assignment edit, no LLM call, and no
network beyond the comment source the caller injects. The only file that can
appear in the state dir is the allowlist last-good cache that
``Engine.__init__`` already maintains; this module never writes it itself.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import assignments as asg_mod
from . import brief as brief_mod
from . import delivery_counters, issuekey, timefmt
from . import needs as needs_mod
from .github_source import NullSource

# The page itself - rows, status card, details, document shell - is one module
# (#144): the collector decides what needs doing, the renderer decides how it
# reads. Re-exported here because every caller and test reaches them through
# ``reporter``, and one import face is what keeps them from drifting.
from .reporter_render import (  # noqa: F401
    _EXPIRY_MARK,
    _EXPIRY_TEXT,
    CATEGORIES,
    CATEGORY_BLOCKED,
    CATEGORY_ROLE,
    CATEGORY_TITLES,
    CATEGORY_USER,
    STYLE,
    _esc,
    _expiry_label,
    _health_line,
    _render_details,
    _render_item,
    _render_status,
    render,
)

#: An item older than this is shown as 过期. Freshness is display only: it never
#: decides whether an item exists, so a wrong clock cannot hide a person's work.
ITEM_STALE_S = 24 * 3600

#: Assignment states that mean "a person has to step in". Both are members of
#: ``assignments.ACTIVE_STATES`` - a test pins that, so this list cannot drift
#: into claiming a state the engine would consider finished.
BLOCKED_STATES = ("blocked", "waiting_person")

#: Outbox states that ask the configured role to reconcile the remote side.
#: ``waiting_person`` is the person's, ``prepared`` is the engine's (replay).
ROLE_OUTBOX_STATES = ("in_flight", "uncertain", "reconcile")



# --------------------------------------------------------------- source probe
def _probe(path: Path, validate) -> dict:
    """``{path, exists, valid, error, data}`` for one JSON file.

    ``exists`` comes from ``is_file()``, never from a reader's empty return:
    "absent" and "present but empty" are different answers here, and only this
    one function is allowed to produce either.
    """
    out = {"path": str(path), "exists": False, "valid": False, "error": "",
           "data": None}
    try:
        out["exists"] = path.is_file()
    except OSError:
        out["exists"] = False
    if not out["exists"]:
        out["error"] = "不存在"
        return out
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        out["error"] = f"不可读: {type(exc).__name__}"
        return out
    try:
        data = json.loads(raw)
    except ValueError as exc:
        out["error"] = f"不是合法 JSON: {str(exc)[:80]}"
        return out
    if not isinstance(data, dict):
        out["error"] = "根节点不是对象"
        return out
    out["data"] = data
    problem = validate(data)
    if problem:
        out["error"] = problem
        return out
    out["valid"] = True
    return out


def _open_now(rec: dict) -> bool:
    """In-flight judgement: the one definition lives in engine_parts.closeout."""
    from .engine_parts import closeout

    return closeout.open_now(rec, asg_mod.ACTIVE_STATES)


def _index_problem(data: dict) -> str:
    """Structural problems that make ``engine.status()`` unusable."""
    issues = data.get("issues", {})
    if not isinstance(issues, dict):
        return "结构非法: issues 不是对象"
    for key, rec in issues.items():
        if not isinstance(rec, dict):
            return f"结构非法: issues[{key!r}] 不是对象"
        rows = rec.get("needs_person")
        if rows is not None and not isinstance(rows, list):
            return f"结构非法: issues[{key!r}].needs_person 不是数组"
    assignments = data.get("assignments", {})
    if not isinstance(assignments, dict):
        return "结构非法: assignments 不是对象"
    for aid, rec in assignments.items():
        if not isinstance(rec, dict):
            return f"结构非法: assignments[{aid!r}] 不是对象"
    table = data.get(needs_mod.MARKS)
    if table is not None and not isinstance(table, dict):
        return "结构非法: 解除旁表不是对象"
    return ""


def _outbox_problem(data: dict) -> str:
    actions = data.get("actions", {})
    if not isinstance(actions, dict):
        return "结构非法: actions 不是对象"
    for aid, rec in actions.items():
        if not isinstance(rec, dict):
            return f"结构非法: actions[{aid!r}] 不是对象"
    attempts = data.get("attempts", {})
    if not isinstance(attempts, dict):
        return "结构非法: attempts 不是对象"
    return ""


def _health_problem(data: dict) -> str:
    # ``health.read`` would answer ``{}`` here too; an empty snapshot carries no
    # field at all, so it says nothing about the engine and reads as unknown.
    if not data:
        return "空对象（没有任何字段）"
    return ""


def probe_source_health(store) -> dict:
    """``{"index"|"outbox"|"health": {exists, valid, error, path, data}}``.

    Called before any reader runs. ``valid`` is only True for a file that is
    present, parses as a JSON object and passes its own structure check.
    """
    return {
        "index": _probe(store.index_path, _index_problem),
        "outbox": _probe(store.outbox_state_path, _outbox_problem),
        "health": _probe(store.health_path, _health_problem),
    }


def _index_ok(probe: dict) -> bool:
    """存在 ∧ 结构合法. A missing index is unknown, not "empty"."""
    return bool(probe.get("exists") and probe.get("valid"))


def _outbox_ok(probe: dict) -> bool:
    """合法. A missing ``outbox_state.json`` is an empty outbox, not unknown.

    That asymmetry is deliberate: no file means nothing was ever dispatched, so
    there is provably nothing unfinished. A *present* file that does not parse
    is the opposite - it may hold a waiting action - and only a strict parse
    can tell the two apart. The report says which case it took.
    """
    return (not probe.get("exists")) or bool(probe.get("valid"))


# ------------------------------------------------------------------- time/mark
def _timestamp(value):
    """Epoch seconds or ISO-8601 -> aware UTC datetime; None when unusable."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _expiry(value, now: datetime) -> dict:
    """Three states, never two: fresh / stale / unknown.

    ``at`` stays the stored UTC string: freshness is computed from it and the
    page converts it at render time (``timefmt``), so no timestamp this module
    holds is ever local.
    """
    stamp = _timestamp(value)
    if stamp is None:
        return {"at": "", "state": "unknown", "age_s": None}
    age = max(0.0, (now - stamp).total_seconds())
    return {"at": stamp.isoformat(timespec="seconds"),
            "state": "stale" if age > ITEM_STALE_S else "fresh",
            "age_s": round(age, 1)}


def _first_line(body) -> str:
    """The first non-empty line, same take as ``brief`` does for a card."""
    text = str(body or "").lstrip()
    lines = text.splitlines()
    return lines[0].strip() if lines else ""


# -------------------------------------------------------------------- quotes
def _comment_id(row):
    """A comment id, whichever key the backend used.

    Index rows key it ``comment_id`` (``needs.cid_of`` reads that); a GitHub or
    fixture comment carries ``id``. Both are read here, and nothing else: an
    unreadable value is None and the caller reports the quote as unavailable
    instead of matching by position.
    """
    if not isinstance(row, dict):
        return None
    for key in ("comment_id", "id"):
        if key in row:
            try:
                return int(row[key])
            except (TypeError, ValueError):
                return None
    return None


class _Quotes:
    """Comment first lines, fetched once per issue. Missing is never silent."""

    def __init__(self, source, *, enabled: bool, source_error: str = ""):
        self.source = source
        self.enabled = enabled
        self.source_error = str(source_error or "")
        self._cache: dict[int, list] = {}

    def _reason_unusable(self) -> str:
        if not self.enabled:
            return "--no-quotes 指定，本轮不读引用"
        # A source the caller could not build explains itself. Saying
        # "github.source=none" here would blame a setting the user never chose.
        if self.source_error:
            return f"数据源不可用: {self.source_error}"
        if self.source is None:
            return "未提供数据源"
        if isinstance(self.source, NullSource):
            return "数据源不可用（github.source=none）"
        return ""

    def first_line(self, number, cid):
        """``(text, why)``; ``why`` is non-empty exactly when text is empty."""
        blocked = self._reason_unusable()
        if blocked:
            return "", blocked
        if cid is None:
            return "", "无评论 id"
        if number is None:
            return "", "定位串里没有单号"
        number = int(number)
        if number not in self._cache:
            try:
                rows = self.source.comments(number)
            except Exception as exc:  # noqa: BLE001  a quote must not kill the page
                return "", f"数据源读取失败: {type(exc).__name__}"
            self._cache[number] = list(rows or [])
        for row in self._cache[number]:
            if _comment_id(row) == int(cid):
                line = _first_line((row or {}).get("body"))
                return (line, "") if line else ("", "评论正文为空")
        return "", f"评论 {int(cid)} 不在数据源返回的评论里"


# --------------------------------------------------------------------- items
def _item(category: str, source: str, *, key, cid, at, reason, locator,
          extra: dict | None = None) -> dict:
    number = issuekey.issue_number(key)
    if number is None and isinstance(key, int) and not isinstance(key, bool):
        number = key
    return {"category": category, "source": source, "key": key,
            "number": number, "cid": None if cid is None else int(cid),
            "at": at, "reason": str(reason or ""), "locator": str(locator),
            "extra": dict(extra or {}), "also_from": [], "also": [], "repeats": 0,
            "quote": "", "quote_error": "", "expiry": {"at": "", "state": "unknown",
                                                       "age_s": None}}


def _bucket_for_reason(reason, cfg: dict | None = None) -> str:
    """Map ``brief._classify`` onto the three first-screen buckets.

    ``_classify`` is the project's one classification rule (user markers first,
    then urgent markers, else a decision). Its private name is used on purpose:
    duplicating the marker tables here is how the two would drift apart. A
    change there must fail the drift test, not silently re-bucket rows.

    ``cfg`` is the engine's config, so markers a project adds under
    ``engine.user_markers``/``engine.urgent_markers`` apply here exactly as they
    do in ``brief``. Passing ``{}`` would silently fall back to the defaults and
    re-bucket every custom marker.
    """
    user, urgent = brief_mod._markers(cfg or {})
    bucket = brief_mod._classify(reason, (user, urgent))
    return CATEGORY_USER if bucket == brief_mod.PRIORITY_USER else CATEGORY_ROLE


def _from_status(row: dict, cfg: dict | None = None) -> dict:
    key = row.get("issue")
    cid = row.get("comment_id")
    locator = str(key)
    if needs_mod.cid_of(cid) is not None:
        locator = f"{locator} comment {int(cid)}"
    return _item(_bucket_for_reason(row.get("reason"), cfg), "index", key=key,
                 cid=cid, at=row.get("at"), reason=row.get("reason"),
                 locator=locator)


def _index_items(engine) -> tuple[list[dict], str]:
    """``engine.status()`` items, plus the damaged-row gap.

    ``needs.is_open`` treats any dict-shaped side-table value as a ruling, so an
    empty ``{}`` or ``{"state": "bogus"}`` would hide a real row (QA P1-3).
    ``needs.py`` owns the fix - the correct rule is "a ruling is a dict whose
    ``state`` is one of ``needs.STATES``" - but this ticket may not touch it.
    So the second call (``all=True``) supplies the rows the filter dropped, and
    only those whose stored ``state`` is *not* a real state are added back. The
    supplement can only ever add: a real ``resolved``/``superseded`` row is
    never resurrected. Backlog: make ``needs.is_open`` validate ``state``.

    The membership test below is a plain string compare, exactly like
    ``needs._state`` (``needs.py:190``) - so ``"Resolved"`` or ``" resolved "``
    is treated as an unusable row on both sides. That is the same latent
    case/whitespace defect, shared on purpose so the two cannot disagree; it is
    not a deliberate design of this ticket, and fixing it means fixing
    ``needs._state`` for everyone.

    ``engine.status()`` also raises on a structurally broken index; the caller
    only gets here after the structure check passed, and any remaining failure
    is reported as "unknown" instead of a traceback.
    """
    try:
        primary = engine.status(all=False)
    except Exception as exc:  # noqa: BLE001  a broken index must not kill the page
        return [], f"engine.status() 失败: {type(exc).__name__}: {exc}"
    cfg = getattr(engine, "cfg", {}) or {}
    items, seen = [], set()
    for row in primary.get("items") or []:
        if not isinstance(row, dict) or row.get("source") != "index":
            continue
        found = _from_status(row, cfg)
        items.append(found)
        seen.add((found["locator"], found["cid"]))
    try:
        broad = engine.status(all=True)
    except Exception:  # noqa: BLE001  the narrow call already answered
        broad = {"items": []}
    for row in broad.get("items") or []:
        if not isinstance(row, dict) or row.get("source") != "index":
            continue
        if "state" not in row:
            continue                      # no stored row: already open via is_open
        if str(row.get("state")) in needs_mod.STATES:
            continue                      # a real ruling: stay suppressed
        found = _from_status(row, cfg)
        if (found["locator"], found["cid"]) in seen:
            continue
        items.append(found)
        seen.add((found["locator"], found["cid"]))
    return items, ""


def _assignment_items(index: dict | None, cfg: dict | None = None) -> list[dict]:
    if not isinstance(index, dict):
        return []
    out = []
    assignments = index.get("assignments") or {}
    for aid, rec in sorted(assignments.items(), key=lambda kv: str(kv[0])):
        if not isinstance(rec, dict):
            continue
        status = str(rec.get("status") or "")
        if status not in BLOCKED_STATES:
            continue
        tomb = rec.get("tombstone") if isinstance(rec.get("tombstone"), dict) else {}
        key = str(rec.get("thread") or rec.get("issue") or "")
        # ``mark_blocked`` records the delivery that failed, so the blocked item
        # has a real comment id whenever one was consumed. Passing it makes the
        # row locatable by comment; a block that never reached a delivery keeps
        # ``cid=None`` and then the action id is its identity.
        cid = tomb.get("cid")
        out.append(_item(CATEGORY_BLOCKED, "assignment", key=key, cid=cid,
                         at=rec.get("updated_at") or tomb.get("at"),
                         reason=tomb.get("reason") or status, locator=aid,
                         extra={"status": status, "delivery": tomb.get("cid"),
                                "attempt": tomb.get("attempt")}))
    return out


def _outbox_items(probe: dict) -> list[dict]:
    if not _outbox_ok(probe):
        return []
    actions = (probe.get("data") or {}).get("actions") or {}
    out = []
    for aid, rec in sorted(actions.items(), key=lambda kv: str(kv[0])):
        if not isinstance(rec, dict):
            continue
        status = str(rec.get("status") or "")
        payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
        if status == "waiting_person":
            category = CATEGORY_BLOCKED
            if str((payload or {}).get("awaiting") or "") == "user":
                category = CATEGORY_USER
        elif status in ROLE_OUTBOX_STATES:
            category = CATEGORY_ROLE
        else:
            continue                     # prepared: the engine replays it
        issue = rec.get("issue")
        key = "" if issue is None else str(issue)
        out.append(_item(category, "outbox", key=key,
                         cid=(rec.get("comment_id")
                              or _cid_from_input_ref(rec)),
                         at=rec.get("updated_at"),
                         reason=rec.get("reason") or status, locator=aid,
                         extra={"status": status, "verb": rec.get("verb"),
                                "input_ref": rec.get("input_ref")}))
    return out


def _cid_from_input_ref(rec: dict):
    """The comment id a *dispatch* was made for, or ``None``.

    ``input_ref`` carries a different thing per action kind - this is the field
    whose overloading produced the phantom ``comment 19`` chip:

    ==================  ==========================  ====================
    kind                ``input_ref`` means        has ``assignment_id``
    ==================  ==========================  ====================
    ``archive``         the delivery (= comment)    yes
    ``needs_person``    the **issue number**        no
    ``route``           a comment id                no
    ==================  ==========================  ====================

    ``waiting_review`` used to be a row here; #143 removed it with the bus
    event. Old rows keep their meaning - the gate reads ``assignment_id``.

    The gate is structural rather than a list of names: ``engine`` always
    attaches an ``assignment_id`` when it dispatches for an assignment, and the
    ``needs_person`` notification (``engine.py:1522``) never does. Reading a
    bare number as a delivery id would collide with a real comment.

    The engine's own defect - the needs_person dispatch not passing
    ``input_ref`` at all - is out of scope for this ticket; this gate is what
    keeps the reporter honest until it is fixed.

    A value that is not a positive integer returns ``None``: a comment id is
    never 0, so ``"0"`` and ``"00"`` must not become one shared identity.
    """
    if not isinstance(rec, dict) or not rec.get("assignment_id"):
        return None
    number = needs_mod.cid_of(rec.get("input_ref"))
    return number if number is not None and number > 0 else None


def _delivery_key(item: dict, repos_for: dict | None = None):
    """``(repo, number, cid)``: one delivery, whichever layer reported it."""
    repo, number = issuekey.split_key(item.get("key"))
    if not repo and number is not None and repos_for:
        owner = repos_for.get(number) or set()
        if len(owner) == 1:
            repo = next(iter(owner))
    return (repo or "", number, item.get("cid"))


def _verb(item: dict) -> str:
    """The action verb, or ``""`` when the row has none - which is a real value.

    Index rows and assignment rows do not know which call failed; only the
    outbox does. ``""`` is therefore not "missing data to be filled in from
    somewhere else", it is the honest answer, and it is what makes such a row
    the right representative (see :func:`_dedupe`).
    """
    return str((item.get("extra") or {}).get("verb") or "")


def _signature(item: dict, repos_for: dict | None = None):
    """Dedupe identity of one item.

    Four rules, and the order matters:

    1. **No comment id -> its own row, keyed by locator, reason and verb.** A
       bare locator is not enough: two ``needs_person`` rows under one issue key
       with no comment id share it, and keying on the locator alone dropped the
       second one silently. ``at`` is deliberately **not** part of the key - two
       reads of the same row differ by a second and would then never merge;
       ``reason`` and ``verb`` are the stable content.
    2. **A comment id -> ``(thread, cid, verb)``, with ``""`` as a verb.** The
       thread is the repository *and* the number (``issuekey`` exists because
       the same number in two repos is two threads). The verb belongs in the key
       for the same reason ``store.action_id`` includes it: ``archive:55`` and
       ``bus_inject:55`` are two different calls on one delivery.
    3. **A bare number matches at most one repository.** ``"7"`` and
       ``owner/demo#7`` are one row only when ``7`` resolves to a single repo in
       this page. With two repos holding issue 7 the bare key is ambiguous and
       stays separate - guessing would silently attach a row to the wrong thread.
    """
    locator = str(item.get("locator") or "")
    verb = _verb(item)
    cid = item.get("cid")
    if cid is None:
        return ("id", locator, str(item.get("reason") or ""), verb)
    repo, number = issuekey.split_key(item.get("key"))
    if number is None and isinstance(item.get("number"), int):
        number = item.get("number")
    if not repo and number is not None and repos_for:
        owner = repos_for.get(number) or set()
        if len(owner) == 1:
            repo = next(iter(owner))
    return ("issue", repo or "", number, int(cid), verb)


#: Which row speaks for a delivery when several layers describe it. An
#: assignment knows *why* it is blocked (the tombstone) and an index row knows
#: the triage reason, so both outrank a bare outbox record for that role.
_REP_RANK = {"assignment": 0, "index": 1, "outbox": 2}


def _absorb(rep: dict, item: dict) -> None:
    """Record a folded-away row on the representative - content included.

    Only the source used to be kept, so two *different* failure reasons on one
    delivery vanished into a single row that showed one of them. Every absorbed
    row keeps its source, verb, reason and locator here, and the page prints
    them; a count nobody can read is the same loss as a dropped row.
    """
    entry = {"source": item["source"], "verb": _verb(item),
             "reason": str(item.get("reason") or ""),
             "locator": str(item.get("locator") or "")}
    rep.setdefault("also", []).append(entry)
    rep["repeats"] = len(rep["also"])
    # Only the *other* layers are worth a chip: repeating the row's own source
    # would print "index+index" and read like a second, different view.
    rep["also_from"] = sorted({e["source"] for e in rep["also"]
                               if e["source"] != rep["source"]})


def _merge_delivery(group: list[dict]) -> dict | None:
    """The representative for one delivery, or ``None`` when nothing merges.

    A verb-less row (assignment/index) represents the delivery whenever one
    exists: it carries the tombstone and the triage reason, and its lack of a
    verb is the truthful statement "this layer does not know which call failed".
    Copying a verb from an outbox row would assert something the assignment
    never claimed - and when the outbox row is a *different* call that also
    failed, copying it hides that failure entirely.

    With no verb-less row, each verb stays its own row: ``archive:55`` and
    ``bus_inject:55`` are two calls, and only the layers that say so can merge
    them.
    """
    verbless = [item for item in group if not _verb(item)]
    if not verbless:
        return None
    return min(verbless, key=lambda item: (_REP_RANK.get(item["source"], 9),
                                           str(item.get("locator") or "")))


def _dedupe(items: list[dict]) -> list[dict]:
    """Fold the layers that describe one event, keeping every reason.

    Rows without a comment id merge only on their full signature (locator,
    reason, verb). Rows with one are grouped per delivery and answered by a
    single representative; everything folded into it lands in ``also``, so
    ``repeats == len(also)`` is the count of what the reader is *not* seeing as
    its own row - and the page lists those reasons.
    """
    repos_for: dict = {}
    for item in items:
        repo, number = issuekey.split_key(item.get("key"))
        if repo and number is not None:
            repos_for.setdefault(number, set()).add(repo)

    out: list[dict] = []
    plain: dict = {}
    deliveries: dict = {}
    for item in items:
        if item.get("cid") is None:
            sig = _signature(item, repos_for)
            first = plain.get(sig)
            if first is None:
                plain[sig] = item
                out.append(item)
            else:
                _absorb(first, item)
            continue
        deliveries.setdefault(_delivery_key(item, repos_for), []).append(item)

    for group in deliveries.values():
        rep = _merge_delivery(group)
        if rep is None:
            out.extend(group)          # no shared representative: keep them all
            continue
        out.append(rep)
        for item in group:
            if item is not rep:
                _absorb(rep, item)
    return out


def _detail(item: dict) -> str:
    sources = [item["source"]] + list(item.get("also_from") or [])
    if "index" in sources:
        key = str(item.get("key") or "")
        if issuekey.split_key(key)[0]:
            return f"python -m super_agent.cli context --issue {key}"
        return "python -m super_agent.cli status --all"
    if "outbox" in sources:
        return "python -m super_agent.cli status --outbox"
    return "python -m super_agent.cli status --all"


# --------------------------------------------------------------- second screen
def _projects(engine, index: dict | None) -> list[dict]:
    """Counts and project names only - never an issue number (the brief rule)."""
    assignments = (index or {}).get("assignments") or {}
    projects = getattr(engine, "projects", None)
    data = getattr(projects, "data", None) if projects is not None else None
    entries = data.get("projects") if isinstance(data, dict) else None
    rows = []
    if isinstance(entries, dict) and entries:
        for name in sorted(entries, key=str):
            entry = entries.get(name) if isinstance(entries.get(name), dict) else {}
            numbers = set()
            for value in entry.get("issues") or []:
                try:
                    numbers.add(int(value))
                except (TypeError, ValueError):
                    continue
            active = 0
            for rec in assignments.values():
                if not isinstance(rec, dict):
                    continue
                try:
                    issue = int(rec.get("issue"))
                except (TypeError, ValueError):
                    continue
                if issue in numbers and _open_now(rec):
                    active += 1
            rows.append({"name": str(name), "issues": len(numbers), "active": active})
        return rows
    counts: dict[str, int] = {}
    for key in (index or {}).get("issues") or {}:
        repo, number = issuekey.split_key(key)
        if number is None:
            continue
        name = repo or "(未限定)"
        counts[name] = counts.get(name, 0) + 1
    return [{"name": name, "issues": n, "active": 0}
            for name, n in sorted(counts.items())]


def _engine_state(engine, health: dict) -> dict:
    store = engine.store
    out = {"pid_lock": False, "health": {}, "heartbeat": {},
           "external_actions": None, "outbox": None, "stuck": None}
    try:
        out["pid_lock"] = store.pid_path.is_file()
    except OSError:
        out["pid_lock"] = False
    probe = health["health"]
    data = probe.get("data") or {}
    if probe["valid"]:
        out["health"] = {"state": "ok", "phase": data.get("phase"),
                         "running": data.get("running"),
                         "last_loop_at": data.get("last_loop_at"),
                         "degraded": data.get("degraded"),
                         "last_error": data.get("last_error")}
    elif not probe["exists"]:
        out["health"] = {"state": "missing", "detail": "health.json 不存在"}
    else:
        out["health"] = {"state": "bad", "detail": probe["error"]}
    out["heartbeat"] = store.load_heartbeat()
    try:
        out["external_actions"] = int(store.load_counters().get("external_actions") or 0)
    except Exception:  # noqa: BLE001  a counter is display only
        out["external_actions"] = None
    if _outbox_ok(health["outbox"]):
        counts: dict[str, int] = {}
        for rec in ((health["outbox"].get("data") or {}).get("actions") or {}).values():
            if isinstance(rec, dict):
                status = str(rec.get("status") or "?")
                counts[status] = counts.get(status, 0) + 1
        out["outbox"] = counts
        try:
            out["stuck"] = len(store.stuck_outbox())
        except Exception:  # noqa: BLE001
            out["stuck"] = None
    return out


def _count_lines(path: Path) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def _file_size(path: Path):
    try:
        return path.stat().st_size
    except OSError:
        return None


def _storage(store) -> dict:
    return {
        "state_dir": str(store.root),
        "index_bytes": _file_size(store.index_path),
        "outbox_state_bytes": _file_size(store.outbox_state_path),
        "events_lines": _count_lines(store.events_path),
        "outbox_lines": _count_lines(store.outbox_path),
        "cursor_issues": len(store.load_cursor().get("issues") or {}),
        "allowlist_cache": (store.root / "allowlist.last-good").is_file(),
    }


def _backlog_summary(index: dict) -> dict:
    index = index if isinstance(index, dict) else {}
    unique: dict[tuple, dict] = {}
    raw = 0
    issues = index.get("issues") if isinstance(index.get("issues"), dict) else {}
    for thread, issue in issues.items():
        rows = issue.get("needs_person") if isinstance(issue, dict) else []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or not needs_mod.is_open(index, thread, row):
                continue
            raw += 1
            cid = needs_mod.cid_of(row)
            key = (thread, cid) if cid is not None else (thread, "row", raw)
            reason = str(row.get("reason") or "未说明")
            group = unique.setdefault(key, {"at": [], "reasons": set()})
            if row.get("at"):
                group["at"].append(str(row["at"]))
            group["reasons"].add(reason)
    reasons: dict[str, int] = {}
    for group in unique.values():
        for reason in group["reasons"]:
            reasons[reason] = reasons.get(reason, 0) + 1
    statuses: dict[str, int] = {}
    nonterminal = 0
    assignments = index.get("assignments") if isinstance(index.get("assignments"), dict) else {}
    for rec in assignments.values():
        if not isinstance(rec, dict):
            continue
        status = str(rec.get("status") or "")
        if _open_now(rec):
            nonterminal += 1
            statuses[status] = statuses.get(status, 0) + 1
    oldest = min((at for group in unique.values() for at in group["at"]), default="")
    return {"raw": raw, "unique": len(unique), "oldest_at": oldest,
            "reasons": sorted(({"reason": key, "count": value}
                               for key, value in reasons.items()),
                              key=lambda row: (-row["count"], row["reason"])),
            "nonterminal": nonterminal, "status_counts": statuses}


# -------------------------------------------------------------------- collect
def collect(engine, *, source=None, quotes: bool = True, now=None,
            source_error: str = "") -> dict:
    """Read the state dir and build the report. Never writes, never raises on data.

    ``source`` supplies comment first lines (fixture/live); ``None`` means "no
    quote is available" and every line says why. ``quotes=False`` is the
    ``--no-quotes`` path: it must not touch a source at all - the caller is
    expected to pass ``NullSource`` and to have skipped constructing a live one.

    ``source_error`` is why the caller had to fall back to ``NullSource`` (a
    fixture that does not exist, an unreadable repo config). It is shown
    verbatim instead of the generic "github.source=none": blaming a setting the
    user did not choose is the same mistake as showing "unknown" as "none".
    """
    store = getattr(engine, "store", None)
    if store is None:
        raise ValueError("collect() needs an engine that carries .store")
    cfg = getattr(engine, "cfg", {}) or {}
    role = str(getattr(engine, "role", "") or cfg.get("role") or "") or "supervisor"
    now_dt = _timestamp(now) or datetime.now(timezone.utc)

    health = probe_source_health(store)
    index_ok = _index_ok(health["index"])
    outbox_ok = _outbox_ok(health["outbox"])

    warnings = []
    if not health["outbox"]["exists"]:
        warnings.append("outbox_state.json 不存在：按「没有未完成动作」处理")

    items: list[dict] = []
    status_error = ""
    if index_ok:
        got, status_error = _index_items(engine)
        items.extend(got)
        items.extend(_assignment_items(health["index"].get("data"), cfg))
    items.extend(_outbox_items(health["outbox"]))
    items = _dedupe(items)

    quote_reader = _Quotes(source, enabled=quotes, source_error=source_error)
    for item in items:
        text, why = quote_reader.first_line(item["number"], item["cid"])
        item["quote"], item["quote_error"] = text, why
        item["expiry"] = _expiry(item["at"], now_dt)
        item["detail"] = _detail(item)

    order = {name: idx for idx, name in enumerate(CATEGORIES)}
    items.sort(key=lambda it: (order.get(it["category"], 9),
                               it["number"] if it["number"] is not None else 10 ** 9,
                               it["cid"] if it["cid"] is not None else -1,
                               it["locator"]))

    known = bool(index_ok and outbox_ok and not status_error)
    reasons = []
    if not index_ok:
        reasons.append(f"index.json {health['index']['error']}")
    if not outbox_ok:
        reasons.append(f"outbox_state.json {health['outbox']['error']}")
    if status_error:
        reasons.append(status_error)

    if known:
        counts = {name: sum(1 for it in items if it["category"] == name)
                  for name in CATEGORIES}
        status = "none" if not any(counts.values()) else "action"
    else:
        counts = {name: None for name in CATEGORIES}
        status = "unknown"

    return {
        "at": now_dt.isoformat(timespec="seconds"),
        "role": role,
        "display_tz": str(cfg.get("display_tz") or timefmt.DEFAULT_TZ),
        "state_dir": str(store.root),
        "sources": {name: {k: v for k, v in probe.items() if k != "data"}
                    for name, probe in health.items()},
        "index_ok": index_ok,
        "outbox_ok": outbox_ok,
        "status": status,
        "counts": counts,
        "items": items,
        "unknown_reasons": reasons,
        "source_error": str(source_error or ""),
        "quotes_missing": sum(1 for it in items if not it["quote"]),
        "warnings": warnings,
        "projects": _projects(engine, health["index"].get("data")),
        "engine": _engine_state(engine, health),
        "storage": _storage(store),
        "backlog": _backlog_summary(health["index"].get("data")),
        # #163: the breaker's drop count, so a report reader can tell「没有丢」
        # from「丢过但没记」. Additive only - no existing key changes meaning.
        # The helper lives in ``delivery_counters`` because this file is over the
        # logic-line target and a new pure function here is a delivery block.
        "breaker_dropped": delivery_counters.report_entry(
            Path(store.root) / delivery_counters.STATE_NAME),
    }


def collect_and_render(engine, *, source=None, quotes: bool = True,
                       now=None, source_error: str = "") -> tuple[dict, str]:
    """``collect`` + ``render`` in one call, for callers that print the page."""
    report = collect(engine, source=source, quotes=quotes, now=now,
                     source_error=source_error)
    return report, render(report)
