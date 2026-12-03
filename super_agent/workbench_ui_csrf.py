"""The answer form's CSRF value: derived from the session, checked on POST (#181).

Why this module exists
----------------------
#151's write surface refuses any POST without the ``X-SAFKC-WRITE`` header,
because a cross-origin form *cannot* set a custom header. That is the right check
for a copyable ``curl`` command and the wrong one for a questionnaire: nobody
types a header to answer a radio button, so the answer form posts normally.

The guarantee has to stay, though — a page that writes on behalf of the operator
must not be reachable from another origin. So the value is **derived, not
stored**:

    value = HMAC(process secret, the credential this request was authorised by)

Two things follow. A cross-site post carries neither our ``SameSite=Strict``
cookie nor (when a password is set) the session cookie, so it cannot compute a
value that matches — the browser does not attach what the HMAC needs. And nothing
has to be written down: no cookie to seed, no file to keep, so a page rendered
before a restart and submitted after it fails **closed** (the secret changed),
which is the direction a forged-value check must fail.

The process secret is the gate's own nonce (:attr:`Gate.nonce`), which exists
already and is per process for the same reason.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from . import workbench_ui_cookie as cookie_mod

#: The form field the page renders and the route compares.
FIELD = "csrf"

#: The header a script may send instead of the field (the questionnaire's own
#: equivalent of ``X-SAFKC-WRITE``).
HEADER = "X-SAFKC-ANSWER"


def secret(gate) -> str:
    """This process's signing secret; a fresh one when the gate has none."""
    found = str(getattr(gate, "nonce", "") or "")
    if found:
        return found
    return secrets.token_urlsafe(18)


def _credential(handler) -> str:
    """What this request was authorised by: the session cookie, else the token.

    The token is read from the **server**, not from the request, so the first
    visit and every later one compute the same value: a request that arrives
    with ``?t=`` and no cookie yet still gets a form that submits. Reading the
    request's cookies instead produced a page whose value stopped matching the
    moment the response seeded the cookie — a form that always refused itself.
    """
    cookies = cookie_mod.values(handler.headers.get("Cookie") or "")
    session = str(cookies.get(cookie_mod.SESSION) or "")
    if session:
        return session
    return str(getattr(getattr(handler, "server", None), "token", "") or "")


def value(gate, handler) -> str:
    """The value the form must echo for **this** request's credential."""
    key = secret(gate).encode("utf-8")
    return hmac.new(key, _credential(handler).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


def matches(gate, handler, given) -> bool:
    """Whether ``given`` is this request's value. Empty never matches."""
    text = str(given or "").strip()
    if not text:
        return False
    return hmac.compare_digest(text, value(gate, handler))


__all__ = ["FIELD", "HEADER", "matches", "secret", "value"]
