"""Which envelope type a five-part title's **role × action** means (#165).

The bug this module exists to fix: ``parse_review`` refuses a ``退回`` whose
author is not a QA session - a guard that must stay, because ``完工`` is also how
every worker reports a delivery. ``envelope.legacy_map`` reused that same parser,
so a **supervisor's** ``退回`` was downgraded to "unknown marker" and no wake
frame was ever generated (#165).

The fix is a fork, not a loosened guard: the review parser keeps its QA check,
and this module answers a **different** question - "which role is allowed to say
this action, and does that action produce an envelope?" Every cell of the
12-action × 4-role table answers one of four things:

``type``
    a registered envelope type (``envelope.TYPES``); the message carries meaning.
``not_needed``
    a legal action that needs no envelope (``接单``, ``交接*``, ``已归档``): the
    dispatch/receipt path already carries it, so treating it as an unknown
    marker is noise, not a defect.
``forbidden``
    a role that may **not** use this action (``[wk-…]-[裁决]``). It stays
    untyped on purpose - a worker typing one word must never release its own
    work - and it is a genuine mismatch worth one log line.
``unregistered``
    an action outside the twelve. A new word may be a real capability, so it is
    mentioned once and never loudly.

:func:`coverage` prints the whole table, and ``python -m super_agent.envelope
--coverage`` renders it. Nothing here reads a body, a file or the clock.
"""
from __future__ import annotations

from . import sessionkeys

#: The four role **families** the matrix columns are written in, in table order.
#: A family decides which cell speaks; the *recorded* role is the exact name
#: (``scout``, not ``worker``) - see :func:`role_name` (#174).
ROLES = ("supervisor", "pm", "qa", "worker")

#: The twelve legal actions (``markers.NOTIFY_ACTIONS``), in charter order.
ACTIONS = ("完工", "收口", "退回", "裁决", "告警", "派单", "接单",
           "交接要求", "交接完成", "交接就绪", "已归档", "调试")

#: ``action -> {role: kind or envelope type}``. A bare string is a type; the
#: four sentinel kinds are spelled out so a reader can tell "no type" apart.
NOT_NEEDED = "not_needed"
FORBIDDEN = "forbidden"
UNREGISTERED = "unregistered"

#: The four columns #165 wrote, unchanged. ``worker`` here means the **one-shot**
#: delivery role; the long-lived prefixes read the same cell unless
#: ``_ASSISTANT_OVERRIDES`` says otherwise (#174).
_WORKER_CELLS = {
    # ``完工`` is every role's "I finished"; only QA's is a review, and only a
    # non-QA session key is a delivery (``parse_delivery``/``parse_review``
    # already decide the two, so these cells never add a type here).
    "完工": {"supervisor": "delivery", "pm": "delivery", "qa": "review",
             "worker": "delivery"},
    # ``收口`` is the supervisor closing a thread. The other three are silent:
    # a PM/QA/worker writing it is an annotation, not a state change.
    "收口": {"supervisor": "supervisor_close", "pm": NOT_NEEDED,
             "qa": NOT_NEEDED, "worker": NOT_NEEDED},
    # ``退回`` from QA is a review (``parse_review`` owns it); from the
    # supervisor it is a **rejection that must wake the PM** (#165).
    "退回": {"supervisor": "supervisor_reject", "pm": FORBIDDEN,
             "qa": "review", "worker": FORBIDDEN},
    # ``裁决`` releases work, so only the two verdict roles may say it. This is
    # the same rule ``_is_pm_or_supervisor_key`` enforces inside the parser.
    "裁决": {"supervisor": "pm_verdict", "pm": "pm_verdict",
             "qa": FORBIDDEN, "worker": FORBIDDEN},
    # ``告警`` asks a person to decide. It carries no state but must not vanish
    # (#130 cid 7154622252: 82 minutes of silence). ``parse_pm_verdict`` already
    # answers ``pm_verdict`` + ``source="escalation"`` for these two roles, and
    # the table records that same answer - a second spelling here would be a
    # second source of truth about the same line.
    "告警": {"supervisor": "pm_verdict", "pm": "pm_verdict",
             "qa": NOT_NEEDED, "worker": NOT_NEEDED},
    # ``派单`` is a dispatch. It never woke anyone through an envelope - the
    # receipt sentinel reads the comment - but leaving it "unknown" is what
    # produced 84 ``envelope.unknown`` rows, nearly all of them dispatches
    # (#165 §3). A type here is a label, not a new wake.
    "派单": {"supervisor": "supervisor_dispatch", "pm": "pm_dispatch",
             "qa": NOT_NEEDED, "worker": NOT_NEEDED},
    "接单": {"supervisor": NOT_NEEDED, "pm": NOT_NEEDED, "qa": NOT_NEEDED,
             "worker": NOT_NEEDED},
    # #174: the three rotation actions. ``rotation.md`` §6.1 step 4 promises a
    # frame per rotation comment, and every cell here used to say
    # ``not_needed`` - so a real handoff produced ``envelope.none`` and the
    # supervisor learned about it from the user.
    #
    # ``交接要求`` is the supervisor ordering a handoff. An assistant may not
    # order its own: that is ``forbidden``, the same shape as a worker's
    # ``裁决`` - a role typing one word must not start a rotation.
    "交接要求": {"supervisor": "rotation_request", "pm": FORBIDDEN,
                 "qa": FORBIDDEN, "worker": FORBIDDEN},
    # ``交接完成`` / ``交接就绪`` are reports **to** the supervisor: the outgoing
    # assistant says the handoff doc is written, the new one says it is ready.
    # A PM rotates too (``rotation.md`` §1), so its cell carries the same type.
    "交接完成": {"supervisor": NOT_NEEDED, "pm": "rotation_done",
                 "qa": NOT_NEEDED, "worker": NOT_NEEDED},
    "交接就绪": {"supervisor": "rotation_ready", "pm": NOT_NEEDED,
                 "qa": NOT_NEEDED, "worker": NOT_NEEDED},
    "已归档": {"supervisor": NOT_NEEDED, "pm": NOT_NEEDED, "qa": NOT_NEEDED,
               "worker": NOT_NEEDED},
    # A probe is not work. ``parse_delivery`` reads it as a delivery so a probe
    # never spends quota; a QA probe is not a review and stays silent.
    "调试": {"supervisor": "delivery", "pm": "delivery", "qa": NOT_NEEDED,
             "worker": "delivery"},
}

#: Cells where a long-lived assistant differs from the one-shot worker. Absent
#: actions mean "the worker column already answers it": a scout's ``完工`` is a
#: delivery, its ``退回`` is forbidden, exactly as before.
_ASSISTANT_OVERRIDES = {
    "交接完成": "rotation_done",
    "交接就绪": "rotation_ready",
}

#: The long-lived prefixes (``sessionkeys.ASSISTANT_PREFIXES``) as roles.
ASSISTANTS = ("scout", "steward", "auditor", "reviewer", "analyst", "planner")

_MATRIX = _WORKER_CELLS

_KINDS = frozenset({NOT_NEEDED, FORBIDDEN, UNREGISTERED})


def role_name(who: str) -> str:
    """The **exact** role of a session key (``scout-…`` → ``scout``), else ``""``.

    This is what a record should say. ``role_family`` folds an assistant into
    ``worker`` because that is the column that answers for it; reporting that
    column as the identity is what made ``events.jsonl`` show ``role: "worker"``
    for a scout (#174 判据 2).
    """
    return sessionkeys.exact_role(str(who or ""))


def role_family(who: str) -> str:
    """The **column** a session key reads (``supervisor``/``pm``/``qa``/``worker``).

    The six long-lived assistants read the ``worker`` column, which is what
    keeps #165's 12×4 matrix meaning what it meant; they differ only where
    ``_ASSISTANT_OVERRIDES`` says so. Identity is :func:`role_name`.
    """
    role = sessionkeys.exact_role(str(who or ""))
    if role in ("supervisor", "pm", "qa"):
        return role
    return "worker" if role else ""


def _resolve(who: str, action: str) -> str:
    """The cell for one title: the column's answer, overridden for assistants."""
    family = role_family(who)
    if not family:
        return FORBIDDEN
    exact = sessionkeys.exact_role(str(who or ""))
    if exact in ASSISTANTS and action in _ASSISTANT_OVERRIDES:
        return _ASSISTANT_OVERRIDES[action]
    row = _MATRIX.get(action)
    return UNREGISTERED if row is None else row.get(family, FORBIDDEN)


def classify(who: str, action: str) -> dict:
    """``{"kind", "type", "role", "action"}`` for one title.

    ``kind`` is a registered envelope type, or one of ``not_needed`` /
    ``forbidden`` / ``unregistered``. ``type`` is the type name only when
    ``kind`` is one; otherwise ``""`` - a caller that wants "does this message
    carry an envelope?" reads ``type``, and one that wants "should this have
    been recognized?" reads ``kind``.

    ``role`` is the **exact** role (:func:`role_name`), not the column: a record
    that said ``worker`` for a scout is the misattribution #174 fixes.
    """
    action = str(action or "").strip()
    role = role_name(who)
    if action not in _MATRIX:
        return {"kind": UNREGISTERED, "type": "", "role": role,
                "action": action}
    cell = _resolve(who, action) if role else FORBIDDEN
    if cell in _KINDS:
        return {"kind": cell, "type": "", "role": role, "action": action}
    return {"kind": "type", "type": cell, "role": role, "action": action}


def unknown_part(body: str, cid) -> dict:
    """The ``unknown_marker`` record: a hash, a cid, never the text (§C.3).

    One builder for both paths that produce it - a title that is a real
    mismatch, and a bracketed line that is not a title at all - so the two
    cannot drift in what they record.
    """
    import hashlib

    from . import markers

    line = markers.first_line(body)
    return {"kind": "unknown_marker",
            "first_line_sha1": hashlib.sha1(
                line.encode("utf-8", "replace")).hexdigest(),
            "comment_id": int(cid)}


def five_part(five: dict, *, body: str, cid) -> dict:
    """The envelope fields a five-part title contributes (#165).

    ``{"type", "declared_kind", "declared_action", "declared_role"}`` plus an
    ``unknown_marker`` reference when the title is a real mismatch. Returned as
    plain data so ``envelope.build`` - which must never read a body - stays the
    only assembler, and this module stays a pure table lookup.

    Calling this is the **fork** §2 asks for: ``parse_review`` keeps its
    ``_is_qa_key`` guard, and "which role may say this action" is answered here
    instead of by loosening that guard.
    """
    info = classify(five.get("who"), five.get("do"))
    out = {"type": info["type"],
           "declared_kind": "" if info["type"] else info["kind"],
           "declared_action": info["action"], "declared_role": info["role"]}
    if not info["type"] and info["kind"] != NOT_NEEDED:
        out["unknown_marker"] = unknown_part(body, cid)
    return out


def cell(who_family: str, action: str) -> str:
    """The raw table cell for a **column**, for the coverage printer and its tests.

    A column answers for the whole family, so the assistant overrides do not
    apply here; a caller holding a key passes it to :func:`classify`.
    """
    row = _MATRIX.get(action)
    if row is None:
        return UNREGISTERED
    return row.get(who_family, FORBIDDEN)


def coverage() -> list:
    """One row per ``(action, role)``: ``{"action", "role", "cell", "type"}``."""
    rows = []
    for action in ACTIONS:
        for role in ROLES:
            value = cell(role, action)
            rows.append({"action": action, "role": role, "cell": value,
                         "type": "" if value in _KINDS else value})
    return rows


def coverage_text() -> str:
    """The 12×4 table as fixed-width text; no cell reads ``?``."""
    head = f"{'--do':<8}" + "".join(f"{r:<22}" for r in ROLES)
    lines = [head]
    for action in ACTIONS:
        cells = "".join(f"{cell(r, action):<22}" for r in ROLES)
        lines.append(f"{action:<8}{cells}")
    return "\n".join(lines)


def mismatch_reason(who: str, action: str, actual_type: str) -> str:
    """Why this comment is a mismatch, or ``""`` when it is not one (#165 §3).

    Three answers, and only the last two are loud:

    * ``not_needed`` - a legal action that never had an envelope. Quiet: this
      is the normal dispatch/receipt path, and shouting here is the message
      storm the user rejected;
    * a declared type that did not arrive - **loud, every one**: each row is a
      separate defect (the "consecutive N" threshold was rejected for exactly
      this reason);
    * ``forbidden``/``unregistered`` - loud, but deduped by ``do + role``
      (caller's job), because the second copy is the same defect.
    """
    info = classify(who, action)
    if str(actual_type or ""):
        return ""
    if info["kind"] == NOT_NEEDED:
        return ""
    if info["kind"] == "type":
        return f"declared {info['type']} but no type was built"
    if info["kind"] == FORBIDDEN:
        return (f"role {info['role'] or '?'} may not use {action!r}"
                if info["role"] else f"{action!r} from an unknown role")
    return f"action {action!r} is not one of the twelve"


def mismatch_key(who: str, action: str) -> str:
    """The dedup key #165 §3 names: ``do + who_role``."""
    return f"{str(action or '').strip()}|{role_family(who) or '?'}"


def main(argv=None) -> int:
    """``--coverage``: print the table; exit 1 if any cell is unanswerable."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if "--coverage" not in args:
        print("usage: python -m super_agent.envelope_actions --coverage",
              file=sys.stderr)
        return 2
    print(coverage_text())
    missing = [row for row in coverage()
               if not row["type"] and row["cell"] == UNREGISTERED]
    if missing:
        print(f"\n{len(missing)} unknown cell(s): {missing}", file=sys.stderr)
        return 1
    return 0


__all__ = ["ACTIONS", "FORBIDDEN", "NOT_NEEDED", "ROLES", "UNREGISTERED",
           "cell", "classify", "coverage", "coverage_text",
           "main", "mismatch_key", "mismatch_reason",
           "role_family"]


if __name__ == "__main__":
    raise SystemExit(main())
