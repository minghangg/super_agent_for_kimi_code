"""Cookie headers for the workbench UI token (#171).

Why this module exists
----------------------
The token lives in a cookie, and the two headers that manage it are **pure**:
they read nothing from the handler and write nothing to it. Keeping them as
methods of the request handler put them in a file that had already passed 300
logic lines, which ``engine_incremental_architecture.md`` §四 forbids for
exactly this reason - a pure function that grows a big file is the debt that
rule exists to stop (#148 was rejected for the same shape).

The 401 side is the subject of #171. A stale cookie used to outrank a valid
``?t=``, so a person who typed the right token was still refused: the engine
mints a new token on every start, the browser re-sends the old cookie with the
form's ``GET /?t=<new>``, and the cookie was read first. Expiring it on the 401
path ends that loop - without it, the next visit sends the same stale value.
"""
from __future__ import annotations

#: The cookie name. Re-exported by ``workbench_ui_serve`` so callers keep one
#: import; the value is fixed, not a parameter.
COOKIE = "safkc_wb_ui"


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


__all__ = ["COOKIE", "clear_header", "token_header"]
