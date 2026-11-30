"""What a brief item *is*: the types and helpers both halves share.

Why this module exists (#147 QA round 2, P0-1)
----------------------------------------------
``brief_sections`` imported ``Item``, ``Problem``, ``_classify``, ``_clip`` and
``_strict_json`` from ``brief``, and ``brief`` imported the six section readers
back from ``brief_sections``. Each import worked only because the other module
was already half-loaded: ``import super_agent.brief_sections`` on its own raised
``AttributeError: partially initialized module``. A module that cannot be
imported by itself is not a module, it is an extension of its importer.

The fix is the shape, not a deferred import: the shared vocabulary moves down
here, and both halves depend on it **one way**. ``brief`` renders and budgets;
``brief_sections`` reads sources; neither imports the other.

What belongs here is only what *cannot* answer a question about a deployment:
two data classes, the priority constants, and three pure helpers that decide how
a line of text is shown. Nothing here reads a file, a clock or a config.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: Sort keys for the budget: a dropped item loses its place by being *less*
#: urgent, and the skeleton is last so a section's own header survives.
PRIORITY_SKELETON = -1
PRIORITY_USER = 0
PRIORITY_DECISION = 1
PRIORITY_URGENT = 2
PRIORITY_NORMAL = 3


@dataclass
class Item:
    """One line of a section: which bucket, how urgent, what it says."""

    section: str
    priority: int
    text: str


@dataclass
class Problem:
    """A source that could not be read. Reported in the header, never dropped."""

    source: str
    detail: str


_REDACT = (
    ("github pat", "ghp_"), ("github pat", "gho_"), ("github pat", "ghs_"),
    ("github pat", "ghu_"), ("github pat", "ghr_"),
    ("fine-grained pat", "github_pat_"),
    ("api key", "sk-"), ("aws key", "AKIA"),
)


def redact(text) -> str:
    """Mask credential-shaped runs. A brief is pasted into transcripts and issues.

    Short forms stay: the mask only fires on the prefix plus a long token body,
    so prose mentioning a prefix and a hyphenated word survives untouched.
    """
    out = str(text or "")
    for _label, prefix in _REDACT:
        idx = 0
        while True:
            at = out.find(prefix, idx)
            if at < 0:
                break
            end = at + len(prefix)
            while end < len(out) and (out[end].isalnum() or out[end] in "_-"):
                end += 1
            if end - (at + len(prefix)) >= 8:
                out = out[:at] + prefix + "<redacted>" + out[end:]
                idx = at + len(prefix) + len("<redacted>")
            else:
                idx = end
    return out


def _clip(text, limit: int) -> str:
    """One line, redacted and clipped; the ellipsis counts against the limit."""
    raw = " ".join(redact(str(text or "")).split())
    if len(raw) <= limit:
        return raw
    return raw[: max(0, limit - 1)] + "…"


#: How a reason is classified when the config declares no markers of its own.
USER_MARKERS = ("[user]", "等用户", "用户拍板")
URGENT_MARKERS = ("[release]", "[urgent]", "发版", "紧急")


def _classify(reason: str, markers=None) -> int:
    """A reason's priority bucket, by the first marker family that matches."""
    user, urgent = markers or (USER_MARKERS, URGENT_MARKERS)
    text = str(reason or "").lower()
    if any(marker in text for marker in user):
        return PRIORITY_USER
    if any(marker in text for marker in urgent):
        return PRIORITY_URGENT
    return PRIORITY_DECISION


def markers(cfg: dict) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(user, urgent)`` marker sets; config may extend the built-ins."""
    engine_cfg = (cfg or {}).get("engine") or {}
    user = tuple(str(m).lower() for m in
                 (engine_cfg.get("user_markers") or USER_MARKERS))
    urgent = tuple(str(m).lower() for m in
                   (engine_cfg.get("urgent_markers") or URGENT_MARKERS))
    return user, urgent


def strict_json(path: Path):
    """``(data, error)``; a corrupt file is reported, never read as empty."""
    import json

    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, ""          # absent is a fresh state dir, not corruption
    except OSError as exc:
        return None, f"{path.name} 不可读: {exc.__class__.__name__}"
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return None, f"{path.name} 不是合法 JSON: {str(exc)[:80]}"
    if not isinstance(data, dict):
        return None, f"{path.name} 根节点不是对象"
    return data, ""


__all__ = ["PRIORITY_DECISION", "PRIORITY_NORMAL", "PRIORITY_SKELETON",
           "PRIORITY_URGENT", "PRIORITY_USER", "URGENT_MARKERS", "USER_MARKERS",
           "Item", "Problem", "_classify", "_clip", "markers", "redact",
           "strict_json"]
