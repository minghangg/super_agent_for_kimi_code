"""The write endpoints, and the three gates before any of them runs (#151).

Merged in from ``workbench_ui_drain`` (2026-12-09): :func:`drain_body` and its
two bounds. A refused verb still owes the client a drained body, and that is a
property of *this* request surface - the same handler that answers 405 is the
one that discards the bytes, so the two stay in one module.

Why this module exists
----------------------
``workbench_ui_serve`` answers GET and refuses every writing verb with 405 — by
construction, which is how the read-only milestone stayed read-only without a
review every time. #151 adds writes, and the one thing that must not change is
that guarantee: a GET still writes nothing, and a POST only writes when it asks
to.

So the write surface is **a table of its own**, beside the read registry rather
than inside it:

    POST /api/config/<operation>/preview.json   -> a diff, and no write
    POST /api/config/<operation>/apply.json     -> a write, with confirm:true

Every request passes three gates, in this order:

1. **Host** — loopback only, the same check the GET side uses
   (``launcher_parts.readapi.host_allowed``). A second copy would be a second
   answer to "which address is this service".
2. **Token + CSRF** — the page's own token (cookie or ``?t=``), **and** a header
   the browser cannot set from another origin. SameSite=Strict on the cookie
   already blocks a cross-site form post; the header is what blocks a
   same-site-but-not-this-page caller, and it costs one line
   (判据 8). It is checked before the body is read, so a refusal never blocks on
   a body that is not coming.
3. **Verb + body** — a JSON object, capped, with ``Content-Type`` named.

What this module does **not** do: decide what an operation means. It resolves the
root and the document, then hands the body to
:mod:`super_agent.workbench_config_service`, which owns the confirm rule and the
transaction. One decision, one place.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_config_service as service
from . import workbench_ui_config as config_mod

#: The header a cross-origin page cannot set. Its *value* is irrelevant; the
#: point is that a form post cannot add it, so a request carrying it came from a
#: script that chose to (our own page, or the operator's own ``curl``).
CSRF_HEADER = "X-SAFKC-WRITE"

#: Largest write body accepted. Every plan here is a handful of fields; 64 KiB is
#: generous for a project entry and small enough that a mistake cannot fill memory.

#: Largest body a refused verb will drain (#81 M3, 4th round). A cap rather
#: than "read whatever it claims": a client can declare any length, and
#: reading it all would let one request hold a thread.
MAX_DRAIN = 1 << 20

#: How long a drain may block, in seconds. ``rfile.read(n)`` waits for ``n``
#: declared bytes; a slow or stalled client never sends them, so without a
#: deadline the 405 is never answered.
DRAIN_TIMEOUT = 5.0
MAX_BODY = 64 * 1024

#: ``operation -> suffix``. The suffix is part of the URL because it is what
#: distinguishes a preview from a write: the same operation name serves both, and
#: a route that guessed from the body would make the URL lie.
SUFFIXES = ("preview", "apply")

#: Path prefix of the write surface. Kept out of the read registry on purpose: a
#: row there would appear in the 404 list of GET routes and claim a page.
PREFIX = "/api/config/"


class WriteError(Exception):
    """A refused write request: ``(status, code, detail)`` for the handler."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def route(path: str) -> tuple[str, str] | None:
    """``(operation, suffix)`` for a write path; ``None`` for anything else.

    Shape-checked, then looked up: the operation must be in
    :data:`super_agent.workbench_config_service.OPERATIONS` — or be one of the two
    exports, which answer on ``preview`` only — so an unknown name is a 405 with
    the list, not a 500 from a missing planner. The suffix must be one of
    :data:`SUFFIXES`: a URL that says neither ``preview`` nor ``apply`` does not
    silently become one of them.
    """
    if not path.startswith(PREFIX) or not path.endswith(".json"):
        return None
    middle = path[len(PREFIX):-len(".json")]
    parts = [part for part in middle.split("/") if part]
    if len(parts) != 2 or parts[1] not in SUFFIXES:
        return None
    known = set(service.PLANNERS) | set(service.READ_ONLY_OPERATIONS)
    return (parts[0], parts[1]) if parts[0] in known else None


def paths() -> list[str]:
    """Every write path, sorted — for the 405 body and for the page's forms.

    An export appears under ``preview`` only, because that is the only suffix it
    answers; offering ``apply`` in the list would advertise a route that refuses.
    A **guarded** operation appears under both, because both work — it is simply
    not offered on the configuration page (#176).
    """
    out = [f"{PREFIX}{op}/{suffix}.json"
           for op in service.PLANNERS for suffix in SUFFIXES]
    out += [f"{PREFIX}{op}/preview.json" for op in service.READ_ONLY_OPERATIONS]
    return sorted(out)


def drain_body(handler) -> int:
    """Read and discard the declared body; return how many bytes were taken.

    Merged here from ``workbench_ui_drain`` (2026-12-09): a refused verb still
    has a body in flight, and leaving it unread breaks in two measured ways -
    the client's write is reset (``ConnectionAbortedError`` in 4 of 160
    requests), and a stalled client pins a thread for ever (50 connections, 50
    extra threads). The two bounds answer different questions: :data:`MAX_DRAIN`
    caps *how much*, :data:`DRAIN_TIMEOUT` caps *how long*.

    The timeout is set on the **socket** and restored in a ``finally``, not on
    the handler class: a class attribute would change every normal GET read.
    The body is read to discard it, never parsed - a refused method must not
    become a parser for untrusted input.

    Never raises: a stalled client, a lying ``Content-Length`` and a broken
    socket all land in the same place, and the caller's answer (405) is due
    either way.
    """
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return 0
    if length <= 0:
        return 0
    want = min(length, MAX_DRAIN)
    connection = handler.connection
    try:
        previous = connection.gettimeout()
    except OSError:
        previous = None
    try:
        connection.settimeout(DRAIN_TIMEOUT)
        try:
            return len(handler.rfile.read(want))
        finally:
            connection.settimeout(previous)
    except (OSError, ValueError):
        # ``socket.timeout`` is an ``OSError``: a stalled client lands here and
        # still gets the 405, because the answer is the caller's job.
        return 0

def limit_for(operation: str) -> int:
    """Body cap for one operation: 64 KiB normally, package budget for imports."""
    if str(operation) in ("config_import", "ledger_import", "rules_import"):
        from . import workbench_config_package as pkg

        return int(pkg.HTTP_MAX_BODY)
    return MAX_BODY


def read_body(handler, *, max_body: int | None = None) -> dict:
    """The request body as a JSON object, or :class:`WriteError`.

    ``Content-Length`` is the only length trusted, and it is capped **before**
    reading: a client that declares 10 MiB is refused without a byte of it being
    read, which is the same rule the GET side's drain uses for the other
    direction. A body that is not an object is refused here rather than three
    layers down as an ``AttributeError``.

    **Every refusal drains what the client is still sending.** A server that
    answers and closes while the body is in flight makes the *client* see a reset
    (measured on Windows: ``WinError 10053`` in roughly one run of three), and a
    reset looks like a crashed service rather than a considered 413. Draining
    first costs the declared bytes and buys a status line the caller can read.
    """
    ctype = str(handler.headers.get("Content-Type") or "")
    if "application/json" not in ctype.lower():
        _refuse(handler, 415, "content_type",
                "写请求必须用 Content-Type: application/json")
    raw_len = str(handler.headers.get("Content-Length") or "").strip()
    try:
        length = int(raw_len)
    except ValueError:
        _refuse(handler, 411, "length_required", "写请求必须带 Content-Length")
    limit = MAX_BODY if max_body is None else int(max_body)
    if length < 0 or length > limit:
        # The declared length is the whole answer: nothing past the cap is read
        # into memory, and the client still gets its status line.
        _refuse(handler, 413, "body_too_large",
                f"请求体上限 {limit} 字节，实际声明 {length}")
    raw = handler.rfile.read(length) if length else b""
    if len(raw) != length:
        raise WriteError(400, "body_truncated",
                         f"请求体声明 {length} 字节，实到 {len(raw)} 字节")
    try:
        body = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError) as exc:
        raise WriteError(400, "body_invalid",
                         f"请求体不是合法 JSON：{type(exc).__name__}: {exc}") from None
    if not isinstance(body, dict):
        raise WriteError(400, "body_invalid",
                         f"请求体应是 JSON 对象，实际是 {type(body).__name__}")
    return body


def _refuse(handler, status: int, code: str, detail: str) -> None:
    """Drain the declared body, then raise. Never returns."""

    drain_body(handler)
    raise WriteError(status, code, detail)


def status_for(out: dict) -> int:
    """The HTTP status for a service result: 200 when it happened, else a refusal.

    Two refusal codes carry meaning the caller acts on, so they are named rather
    than folded into one 400:

    * ``409`` — the two project sources disagree (判据 12): the request is
      well-formed and the deployment is inconsistent, so retrying it unchanged
      will fail again until the operator fixes the table.
    * ``400`` — every other refusal, including a missing ``confirm: true``
      (判据 2). The body keeps the reason; the status only says "your request".
    """
    if out.get("ok"):
        return 200
    return 409 if out.get("code") == "sources_disagree" else 400


def dispatch(insp: dict, operation: str, suffix: str, body: dict, *,
             runtime_root=None) -> dict:
    """Run one preview, apply or export against the deployment ``insp`` describes.

    The root and the private document come from the inspection the server was
    built with — the same one every page renders — so a write cannot land in a
    deployment the page was not showing. A refusal here is a *result*
    (``ok=False``), not an exception: the caller renders it as JSON with 200 and
    the page shows the reason, exactly like every other service answer.

    An export answers on the **preview** suffix and refuses the apply one: it
    produces text, so "apply" would be a second identical read dressed as a
    write, and a route that accepted it would make the two suffixes mean the
    same thing.
    """
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code") or "inspection_failed",
                "errors": list(insp.get("errors") or ["工作台根未解析"]),
                "warnings": [], "evidence": {}}
    ev = insp["evidence"]
    root = Path(ev["root"])
    config_path = Path(ev["config_path"])
    doc, problem = config_mod.document(config_path)
    if problem:
        return {"ok": False, "code": "config_unreadable",
                "errors": [problem], "warnings": [], "evidence": {}}
    engine_ctx = ev.get("engine_config") or {}
    if operation in service.READ_ONLY_OPERATIONS:
        if suffix == "apply":
            return {"ok": False, "code": "export_is_read_only",
                    "errors": [(f"{operation} 是导出（只读）：请用 preview 端点取回文本，"
                                "apply 不重复执行")], "warnings": [], "evidence": {}}
        return service.export(root, doc, operation, body, engine=engine_ctx)
    if suffix == "preview":
        return service.preview(root, doc, operation, body, engine=engine_ctx,
                               runtime_root=runtime_root)
    return service.apply(root, doc, operation, body, engine=engine_ctx,
                         runtime_root=runtime_root)


__all__ = ["CSRF_HEADER", "DRAIN_TIMEOUT", "MAX_BODY", "MAX_DRAIN", "PREFIX",
           "SUFFIXES", "WriteError", "dispatch", "drain_body", "limit_for",
           "paths", "read_body", "route", "status_for"]
