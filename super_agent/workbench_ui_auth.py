"""Where the standing password lives, and what its numbers mean (#176).

Why this module exists
----------------------
The password is a **file fact**, not a process fact: it has to survive a restart
(判据 1: 「重启引擎后 Cookie 仍有效」), so it cannot sit beside the per-start
token in :mod:`super_agent.workbench_ui_serve`. It also must not go into
``config/agent.json``: the launcher reads ``workbench_ui`` from its ``--config``
JSON only (README, 实测), and ``agent_config`` has no mapping for the section, so
a value written there would be read by nothing — the "looks configured, is not"
failure this repository keeps paying for.

So it gets its own document under ``config/``, which is the directory the
workbench already treats as configuration (backed up, exported by name, written
through the #151 transaction):

    config/workbench_ui.json
    {"schema_version": 1,
     "workbench_ui": {"password_hash": "pbkdf2_sha256$...", "session_days": 30,
                      "max_failures": 5, "lockout_minutes": 15}}

**A broken file is a refusal, not "no password".** The difference matters: an
unreadable hash read as "no password configured" would open the page to whoever
is on the machine, which is the one failure this whole issue exists to prevent.
:func:`settings` therefore answers ``ok=False`` with the reason, and the server
answers 503 rather than a login form nobody can satisfy.
"""
from __future__ import annotations

import json
from pathlib import Path

#: The document, relative to the workbench root.
FILE_REL = "config/workbench_ui.json"

#: The section inside it. Named after the config key the issue spells
#: (``workbench_ui.password_hash``), so the file and the issue read the same.
SECTION = "workbench_ui"

#: Defaults the issue states: 30-day cookie, 5 failures, and — not stated in the
#: issue but required by "锁定 M 分钟" — 15 minutes. Stated once, here, so the
#: page, the refusal and the test read the same numbers.
DEFAULT_SESSION_DAYS = 30
DEFAULT_MAX_FAILURES = 5
DEFAULT_LOCKOUT_MINUTES = 15

#: Accepted ranges. A cookie lifetime of zero would be a session no browser sends;
#: a year is the longest horizon a personal page needs.
SESSION_DAYS_RANGE = (1, 3650)
MAX_FAILURES_RANGE = (1, 1000)
LOCKOUT_MINUTES_RANGE = (1, 1440)


def path(root) -> Path:
    """``<root>/config/workbench_ui.json``."""
    return Path(root) / FILE_REL


def document(root) -> tuple[dict, str]:
    """``(document, problem)``. A missing file is an empty document, not an error."""
    target = path(root)
    if not target.is_file():
        return {}, ""
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{FILE_REL} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, f"{FILE_REL} 顶层应是 JSON 对象，实际是 {type(data).__name__}"
    return data, ""


UI_KEYS = ("password_hash", "session_days", "max_failures", "lockout_minutes",
           "leftover_days")
TOP_KEYS = ("schema_version", SECTION)


def document_problem(doc) -> str:
    """Pure shape/range check for ``config/workbench_ui.json`` (no side effects).

    Top-level keys are ``schema_version``/``workbench_ui`` (underscore comments
    exempt); the section accepts the five known fields only. ``leftover_days``
    is validated here too, with the range :mod:`workbench_ui_project_sources`
    enforces, so a package cannot drop it while fixing the password fields.
    """
    if not isinstance(doc, dict):
        return f"顶层应是 JSON 对象，实际是 {type(doc).__name__}"
    for key in doc:
        name = str(key)
        if name.startswith("_"):
            continue
        if name not in TOP_KEYS:
            return f"未知配置键 {name}；该段允许：{', '.join(TOP_KEYS)}"
    version = doc.get("schema_version")
    if version is not None and (isinstance(version, bool)
                                or not isinstance(version, int)):
        return f"schema_version 应为整数，实际是 {version!r}"
    section = doc.get(SECTION)
    if section is None:
        return ""
    if not isinstance(section, dict):
        return f"{SECTION} 应是对象，实际是 {type(section).__name__}"
    for key in section:
        name = str(key)
        if name.startswith("_"):
            continue
        if name not in UI_KEYS:
            return (f"未知配置键 {SECTION}.{name}；该段允许："
                    + ", ".join(UI_KEYS))
    if "password_hash" in section and not isinstance(section["password_hash"], str):
        return (f"{SECTION}.password_hash 应为字符串，实际是 "
                f"{type(section['password_hash']).__name__}")
    checks = (("session_days", DEFAULT_SESSION_DAYS, SESSION_DAYS_RANGE, int),
              ("max_failures", DEFAULT_MAX_FAILURES, MAX_FAILURES_RANGE, int),
              ("lockout_minutes", DEFAULT_LOCKOUT_MINUTES,
               LOCKOUT_MINUTES_RANGE, float),
              ("leftover_days", 7, (1, 365), int))
    for key, default, limits, kind in checks:
        if key not in section:
            continue
        raw = section[key]
        if isinstance(raw, bool):
            return f"{SECTION}.{key} 不是数字：{raw!r}"
        if key == "leftover_days":
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return f"{SECTION}.{key} 不是整数：{raw!r}"
        else:
            _, problem = _number(section, key, default, limits, kind)
            if problem:
                return problem
            continue
        low, high = limits
        if not low <= value <= high:
            return f"{SECTION}.{key} 越界（{low}-{high}）：{value}"
    return ""


def _number(section: dict, key: str, default, limits, kind=float) -> tuple:
    """``(value, problem)`` for one bounded number."""
    raw = section.get(key)
    if raw in (None, ""):
        return default, ""
    try:
        value = kind(raw)
    except (TypeError, ValueError):
        return default, f"{SECTION}.{key} 不是数字：{raw!r}"
    low, high = limits
    if not low <= value <= high:
        return default, f"{SECTION}.{key} 越界（{low}-{high}）：{value}"
    return value, ""


def settings(root) -> dict:
    """Everything the login path needs, or ``ok=False`` with the reason.

    ``configured`` is ``bool(hash)``: an empty or absent hash means the page keeps
    the per-start token (#176 判据 2), which is the behaviour that shipped.
    """
    if root is None:
        return {"ok": True, "problem": "", "configured": False, "hash": "",
                "session_days": DEFAULT_SESSION_DAYS,
                "max_failures": DEFAULT_MAX_FAILURES,
                "lockout_minutes": DEFAULT_LOCKOUT_MINUTES}
    doc, problem = document(root)
    if problem:
        return {"ok": False, "problem": problem, "configured": True, "hash": "",
                "session_days": DEFAULT_SESSION_DAYS,
                "max_failures": DEFAULT_MAX_FAILURES,
                "lockout_minutes": DEFAULT_LOCKOUT_MINUTES}
    section = doc.get(SECTION)
    if section is None:
        section = {}
    if not isinstance(section, dict):
        return {"ok": False, "problem": f"{SECTION} 应是对象，实际是 {type(section).__name__}",
                "configured": True, "hash": "",
                "session_days": DEFAULT_SESSION_DAYS,
                "max_failures": DEFAULT_MAX_FAILURES,
                "lockout_minutes": DEFAULT_LOCKOUT_MINUTES}
    stored = str(section.get("password_hash") or "").strip()
    days, days_problem = _number(section, "session_days", DEFAULT_SESSION_DAYS,
                                 SESSION_DAYS_RANGE, int)
    failures, failures_problem = _number(section, "max_failures",
                                         DEFAULT_MAX_FAILURES, MAX_FAILURES_RANGE, int)
    minutes, minutes_problem = _number(section, "lockout_minutes",
                                       DEFAULT_LOCKOUT_MINUTES, LOCKOUT_MINUTES_RANGE)
    problem = days_problem or failures_problem or minutes_problem
    return {"ok": not problem, "problem": problem, "configured": bool(stored),
            "hash": stored, "session_days": days, "max_failures": failures,
            "lockout_minutes": minutes}


__all__ = ["DEFAULT_LOCKOUT_MINUTES", "DEFAULT_MAX_FAILURES", "DEFAULT_SESSION_DAYS",
           "FILE_REL", "LOCKOUT_MINUTES_RANGE", "MAX_FAILURES_RANGE", "SECTION",
           "SESSION_DAYS_RANGE", "TOP_KEYS", "UI_KEYS", "document",
           "document_problem", "path", "settings"]
