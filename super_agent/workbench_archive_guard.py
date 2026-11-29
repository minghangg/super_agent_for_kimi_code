"""What must not be archived: an active Assignment, or a pin (#81 2b-2, §7).

Why this module exists
---------------------
§7 has one sentence that decides the whole safety of archiving: "活动 Assignment、
pin、未知来源和 hash 变化阻止移动". Hash change is about *when* (it is caught by
re-scanning at apply time, and lives in :mod:`workbench_archive_scan`);
assignment and pin are about *what*, and they are the two answers this module
gives. Both come from the repository's own written design for artifacts —
``docs/design-philosophy/05-artifact-recycle-bin.zh.md`` §5 declares a sidecar
JSON beside every artifact carrying ``assignment_id`` and ``retention.pinned``.
Reusing that shape means archive has one metadata format, not a second one
invented for this milestone.

Three refusals, and why the failing one is the third
----------------------------------------------------
* **active assignment** — the work is still in flight; archiving it would move a
  file out from under a worker whose assignment record still names it.
* **pinned** — the operator said "keep this where it is" for an open issue, an
  audit or a review.
* **the sidecar cannot be read** — *not* "assume no claim". A sidecar that does
  not parse might be the very file that says "pinned", and treating an unreadable
  claim as an absent claim is how the guard silently stops guarding. The file is
  skipped with the reason printed, and the operator fixes the sidecar.

Assignment state comes from ``<root>/data/index.json`` — the engine's own record,
not a copy. A missing index is an empty one (a fresh workbench has no
assignments); an **unreadable** index refuses the whole scan, because then
"is this file claimed" has no answer and proceeding would be a guess.

Decision rule: *skip*, never *delete* and never *relocate by force*. §7 keeps the
source, so a blocked file is simply left alone and reported.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import assignments

#: The file a workbench's assignment records live in, relative to the root.
#: Only ``data/`` — ``AGENTS.md`` §3 says the legacy ``state/`` root must be
#: declared explicitly, so reading it as a fallback would be the silent guess
#: #140 removed.
INDEX_REL = ("data", "index.json")

#: Suffix appended to an artifact's own name to find its sidecar
#: (``x.log`` -> ``x.log.json``). One spelling, so a reviewer can predict it.
SIDECAR_SUFFIX = ".json"

#: Sidecar keys this module reads. Documented here rather than in three places.
ASSIGNMENT_KEYS = ("assignment_id", "assignment_ids")
PIN_KEY = "pinned"


class ClaimIndexUnreadable(RuntimeError):
    """``data/index.json`` exists but cannot be read: claims are unknown.

    A runtime error rather than a ``result`` because the caller has no partial
    answer to hand back — the scan is refused, and the message names the file so
    the operator can repair it.
    """


def active_ids(root) -> set[str]:
    """Every assignment id in an **active** state, from the engine's own index.

    Missing index = no assignments (a fresh workbench). Present but unparsable =
    :class:`ClaimIndexUnreadable`, because "no claim" must never be the answer to
    "I could not read the claims".
    """
    path = Path(root).joinpath(*INDEX_REL)
    if not path.is_file():
        return set()
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ClaimIndexUnreadable(
            f"{path} 读不出（{type(exc).__name__}: {exc}）："
            "无法确认哪些文件仍在活动 Assignment 下，拒绝归档") from None
    if not isinstance(doc, dict):
        raise ClaimIndexUnreadable(
            f"{path} 顶层应是 JSON 对象，实际是 {type(doc).__name__}："
            "无法确认活动 Assignment，拒绝归档")
    table = doc.get("assignments")
    if table is None:
        return set()
    if not isinstance(table, dict):
        raise ClaimIndexUnreadable(
            f"{path} 的 assignments 应是对象，实际是 {type(table).__name__}："
            "无法确认活动 Assignment，拒绝归档")
    return {str(aid) for aid, rec in table.items()
            if isinstance(rec, dict) and assignments.is_active(rec)}


def sidecar_for(path) -> Path:
    """The sidecar path for ``path``: the artifact's own name plus ``.json``."""
    target = Path(path)
    return target.with_name(target.name + SIDECAR_SUFFIX)


def block_reason(path, active: set[str]) -> str:
    """Why ``path`` may not be archived; ``""`` when it may.

    ``active`` is the set from :func:`active_ids`, passed in rather than read here
    so one scan reads the index once instead of once per file.
    """
    sidecar = sidecar_for(path)
    if not sidecar.is_file():
        return ""
    return claim_in_file(sidecar, active)


def claim_in_file(path, active: set[str]) -> str:
    """The claim the file **itself** holds, read as a sidecar; ``""`` when none.

    Split out from :func:`block_reason` (QA 7248076194 follow-up): one caller asks
    "does ``x``'s sidecar claim it", another asks "does this file, which *is* a
    sidecar, carry a live claim of its own". Same document, same rules, and the
    messages stay identical so a report never says two things about one claim.
    """
    name = Path(path).name
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # Not "no claim": the unreadable file may be the one that says "pinned".
        return f"sidecar_unreadable: {name}（{type(exc).__name__}）"
    if not isinstance(doc, dict):
        return f"sidecar_unreadable: {name} 顶层不是 JSON 对象"
    for key in ASSIGNMENT_KEYS:
        value = doc.get(key)
        if isinstance(value, str) and value:
            names = [value]
        elif isinstance(value, list):
            names = [str(item) for item in value if str(item or "").strip()]
        else:
            continue
        claimed = sorted(one for one in names if one in active)
        if claimed:
            return f"active_assignment: {', '.join(claimed)}（{name}）"
    retention = doc.get("retention")
    if isinstance(retention, dict) and retention.get(PIN_KEY) is True:
        return f"pinned: {name} 的 retention.{PIN_KEY}=true"
    if doc.get(PIN_KEY) is True:
        return f"pinned: {name} 的 {PIN_KEY}=true"
    return ""


def sidecar_owner(path, present) -> Path | None:
    """The artifact ``path`` describes, when ``path`` is itself a sidecar.

    A sidecar is not independent evidence: it is the *claim* about another file.
    Archiving it while the file it describes stayed behind puts a live claim
    inside the archive for an artifact that never arrived — the exact
    contradiction QA reproduced (cid 7248076194), where ``live.md.json`` said
    ``asg_live_1`` was working while ``live.md`` was refused for that same claim.

    ``present`` is the set of files the caller can see: an orphaned ``x.json``
    whose artifact is not there describes nothing, so it is not a sidecar for this
    purpose. Refusing every ``.json`` would make historical evidence
    unarchivable, which is worse than the gap this closes.
    """
    if not is_sidecar_name(path):
        return None
    name = Path(path).name
    owner = Path(path).with_name(name[:-len(SIDECAR_SUFFIX)])
    return owner if owner in present else None


def is_sidecar_name(path) -> bool:
    """True when the **name** looks like a sidecar (ends with the suffix).

    About the name, not the directory: whether it has a subject to follow is
    :func:`sidecar_owner`'s question, and the two are asked separately because an
    orphan is still a claim carrier for the purpose of its own content.
    """
    name = Path(path).name
    return name.endswith(SIDECAR_SUFFIX) and name != SIDECAR_SUFFIX


def inherited_reason(path, present, active) -> str:
    """Why ``path`` is blocked because the artifact it describes is; ``""`` if not.

    One rule: "a claim carrier follows its artifact". If the artifact is refused,
    the sidecar that made the claim is refused with it — an archive must not hold
    a claim whose subject was deliberately left out.

    The walk goes **up the whole chain**, not one step: ``x.json.json`` describes
    the sidecar of ``x``, and archiving it beside a batch that refused ``x`` is
    the same contradiction one level deeper (measured). Each step strips one
    suffix, so the chain is finite; ``seen`` is a belt-and-braces guard against a
    pathological name that maps to itself.

    The chain's answer wins over the file's own claim, because "this belongs to
    ``x``, and ``x`` was refused" is the fact the operator acts on. The own-claim
    check therefore only speaks for an orphan, where there is no chain at all.
    """
    seen: set[Path] = set()
    current = Path(path)
    while True:
        owner = sidecar_owner(current, present)
        if owner is None or owner in seen:
            # An *orphan* sidecar has no subject to follow, but it can still
            # carry a live claim of its own: shipping that into the archive is
            # the same "claim without its subject" this rule forbids. An empty
            # answer would be a silent pass at the one place that matters most.
            if current == Path(path):
                own = claim_in_file(path, active)
                if own and not own.startswith("sidecar_unreadable"):
                    return (f"self_claim: {path.name} 自身携带 claim（{own}），"
                            "不随归档下架")
            return ""
        seen.add(owner)
        claim = block_reason(owner, active)
        if claim:
            return (f"sidecar_of_blocked: {owner.name} 被拦（{claim}），"
                    "它的 sidecar 随之下架")
        current = owner


__all__ = ["ASSIGNMENT_KEYS", "INDEX_REL", "PIN_KEY", "SIDECAR_SUFFIX",
           "ClaimIndexUnreadable", "active_ids", "block_reason", "claim_in_file",
           "inherited_reason", "is_sidecar_name", "sidecar_for", "sidecar_owner"]
