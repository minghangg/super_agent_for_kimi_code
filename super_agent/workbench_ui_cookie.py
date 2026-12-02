"""Cookie headers for the workbench UI: token, session, form nonce (#171, #176).

Why this module exists
----------------------
The cookie lives in a header and the headers are **pure**: they read nothing from
the handler and write nothing to it. Keeping them as methods of the request
handler put them in a file that had already passed 300 logic lines, which
``engine_incremental_architecture.md`` §四 forbids for exactly this reason - a
pure function that grows a big file is the debt that rule exists to stop (#148
was rejected for the same shape).

Three cookies now, each with one job:

* ``safkc_wb_ui`` — this process's token (#81). Expired on the 401 path, which is
  the whole fix of #171: a stale cookie used to outrank a valid ``?t=``.
* ``safkc_wb_sess`` — the standing session (#176), signed with the stored
  password hash so a restart does not end it.
* ``safkc_wb_form`` — a per-process nonce the login form echoes back. It is what
  makes a cross-site POST to ``/login`` fail: ``SameSite=Strict`` keeps the
  cookie out of that request, so the echo cannot match.
"""
from __future__ import annotations

#: The cookie name. Re-exported by ``workbench_ui_serve`` so callers keep one
#: import; the value is fixed, not a parameter.
COOKIE = "safkc_wb_ui"

#: The standing session cookie (#176).
SESSION = "safkc_wb_sess"

#: The form nonce cookie. Not a secret: it only proves the form came from a page
#: this process rendered *and* that the browser attached our cookie.
FORM = "safkc_wb_form"


def token_header(token: str) -> dict:
    """The ``Set-Cookie`` that seeds this process's token."""
    return {"Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; "
                          "SameSite=Strict"}


def clear_header() -> dict:
    """The ``Set-Cookie`` that expires a stale one on the 401 path.

    ``Max-Age=0`` rather than a value the browser might keep: the header has to
    say "forget this", and an empty value with a positive age is a cookie that
    still exists.
    """
    return {"Set-Cookie": f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; "
                          "Max-Age=0"}


def session_header(value: str, *, max_age: int) -> dict:
    """The ``Set-Cookie`` for a standing session.

    ``Max-Age`` is the configured lifetime; the value carries its own expiry as
    well, so a browser that ignores the attribute still gets a refusal from the
    signature rather than an eternal session.
    """
    return {"Set-Cookie": f"{SESSION}={value}; Path=/; HttpOnly; "
                          f"SameSite=Strict; Max-Age={int(max_age)}"}


def session_clear() -> dict:
    """Log out: expire the session cookie."""
    return {"Set-Cookie": f"{SESSION}=; Path=/; HttpOnly; SameSite=Strict; "
                          "Max-Age=0"}


def form_header(nonce: str) -> dict:
    """Seed the form nonce. Session-scoped: no ``Max-Age``, so it dies with the
    browser session and cannot become a standing credential of its own."""
    return {"Set-Cookie": f"{FORM}={nonce}; Path=/; HttpOnly; SameSite=Strict"}


def values(raw: str) -> dict:
    """``name -> value`` for a ``Cookie`` header. First occurrence wins.

    Pure and tiny on purpose: the three readers below must agree about how a
    header is split, and a second splitter is where a value with ``=`` in it
    starts being read differently by two callers.
    """
    out: dict = {}
    for part in str(raw or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name and name not in out:
            out[name] = value
    return out


__all__ = ["COOKIE", "FORM", "SESSION", "clear_header", "form_header",
           "session_clear", "session_header", "token_header", "values"]
