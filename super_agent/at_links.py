"""Where a questionnaire link points: the workbench page, or the legacy port.

Why this module exists (#181)
-----------------------------
A ``questions`` frame carries one URL, and until #181 that URL could only be
``http://127.0.0.1:58731/q/<qid>`` — the standalone service. #157 moved the
questionnaire into the workbench (D into E), so the link now has to name the
workbench's own page while the old port keeps answering the same files.

One decision, one place: the engine and ``requirement_cli`` both file questions,
and two spellings of "which page" is how one surface keeps handing out links to a
service the operator has retired.

**The mode is configuration, not a guess.** ``engine.at_question_page`` is
``workbench`` (default, per #157) or ``at_serve`` (the legacy link, still
working). No probing: a link that resolves differently depending on whether a
port answers today is a link whose destination changes under the reader.

**No published address means the old link, not a made-up one.** The workbench
writes its URL to ``<root>/workbench_ui.url`` (token included) when its leg
binds. When that file is absent — the leg is off, or has never started — the
answer is the legacy link, which exists independently of any running page. A
default of ``http://127.0.0.1:58733/questions/...`` would be a link to a port
nobody promised to bind, and an unreachable link reads as "the question is gone".
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

#: The config key that selects the surface, and its two values.
MODE_KEY = "at_question_page"
WORKBENCH = "workbench"
LEGACY = "at_serve"

#: The URL file the workbench leg publishes (:data:`launcher_parts.workbench_leg.URL_FILE`).
URL_FILE = "workbench_ui.url"

#: The workbench path one question answers on.
PAGE_PREFIX = "/questions"


def page_path(qid: str) -> str:
    """``/questions/<qid>`` — the page inside the workbench."""
    return f"{PAGE_PREFIX}/{qid}"


def mode(cfg: dict) -> str:
    """``workbench`` unless ``engine.at_question_page`` names the legacy surface."""
    value = str(((cfg or {}).get("engine") or {}).get(MODE_KEY) or "").strip().lower()
    return LEGACY if value == LEGACY else WORKBENCH


def base(root) -> str:
    """``http://host:port`` the workbench published, or ``""`` when it has not.

    The file holds ``<url>/?t=<token>``; only the origin half is used. The
    fragment and query are dropped rather than concatenated, because a link
    carrying somebody else's token is a token in an Issue comment.
    """
    path = Path(root) / URL_FILE
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def link(*, root, cfg: dict, qid: str, port: int) -> str:
    """The URL one question is addressed by, on the configured surface."""
    from . import at_serve

    if mode(cfg) == LEGACY:
        return at_serve.url(port, qid)
    origin = base(root)
    if not origin:
        return at_serve.url(port, qid)
    return origin + page_path(qid)


def port_of(cfg: dict) -> int:
    """``engine.at_question_port`` or the service default, in one spelling.

    Both the engine and ``requirement_cli`` read it, and both used to spell the
    ``int(... or DEFAULT_PORT)`` fallback themselves.
    """
    from . import at_serve

    try:
        return int(((cfg or {}).get("engine") or {}).get("at_question_port")
                   or at_serve.DEFAULT_PORT)
    except (TypeError, ValueError):
        return at_serve.DEFAULT_PORT


__all__ = ["LEGACY", "MODE_KEY", "PAGE_PREFIX", "URL_FILE", "WORKBENCH", "base",
           "link", "mode", "page_path", "port_of"]
