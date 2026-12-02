"""Cookie helpers for the login cases (#176).

Why a module
------------
Four pure helpers sat in ``test_iss176_password.py``, which is already past 300
logic lines — the same shape ``worker.md`` §3.1 refuses in product code, and the
reason :mod:`page_support` exists for the page suites. They are test scaffolding:
nothing under ``super_agent`` imports this, and the product code must not learn a
second way to parse a ``Set-Cookie`` header from a test.

``cookies`` is the one parser. ``cookie_value`` and ``cookie_header`` are the two
directions a case needs — read one value out of a response, and send several back
in a request — and both go through it, so a response with two cookies on one line
cannot be read one way by one case and another way by the next.
"""
from __future__ import annotations

import urllib.request

#: The session cookie's name, spelled once here because three cases look it up.
SESSION_COOKIE = "safkc_wb_sess"

#: The form nonce cookie's name.
FORM_COOKIE = "safkc_wb_form"


def cookies(headers) -> dict:
    """``name -> value`` for every ``Set-Cookie`` on a response."""
    out = {}
    for value in headers.get_all("Set-Cookie") or []:
        first = value.split(";")[0]
        key, _, found = first.partition("=")
        out[key.strip()] = found
    return out


def cookie_value(headers, name: str) -> str:
    """One cookie's value, or ``""`` when the answer did not set it."""
    return cookies(headers).get(name, "")


def cookie_header(values: dict) -> str:
    """Several cookies as one ``Cookie`` request header."""
    return "; ".join(f"{name}={value}" for name, value in values.items())


def session_of(headers) -> str:
    """The session cookie an answer set, or ``""``."""
    return cookie_value(headers, SESSION_COOKIE)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A client that reports a 303 instead of following it.

    ``urllib`` follows redirects by default, and a followed 303 to ``/`` arrives
    without the cookie the answer just set — so a correct login read as a 401.
    A case about what the *server* answered must not be judged on what the client
    did next.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


#: The opener the login cases use. One instance, so every case refuses redirects.
OPENER = urllib.request.build_opener(_NoRedirect)


__all__ = ["FORM_COOKIE", "OPENER", "SESSION_COOKIE", "cookie_header",
           "cookie_value", "cookies", "session_of"]
