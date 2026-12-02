"""The password hash and the cookie signed with it (#176).

Why this module exists
----------------------
The page had one credential: a token minted per start
(:mod:`super_agent.workbench_ui_serve`), which cannot be a standing password
because it dies with the process. #176 asks for a persistent one, and the two
rules it states are security properties rather than preferences:

* **only the hash is stored.** ``hashlib.pbkdf2_hmac`` with a random per-password
  salt and 600 000 iterations — OWASP's 2023 floor for PBKDF2-HMAC-SHA256 — kept
  as ``pbkdf2_sha256$<iterations>$<salt>$<hash>``. The plaintext exists only in
  the request that set it; nothing here writes it anywhere.
* **the session cookie is signed with the stored hash.** The value is
  ``<expiry>.<HMAC-SHA256(hash, expiry)>``, so verification needs nothing but the
  config file. Two consequences fall out of that choice instead of from a second
  store of secrets: a restarted engine accepts yesterday's cookie (the hash did
  not change), and changing the password invalidates every outstanding one (the
  key did).

Standard library only — 边界「哈希算法用标准库，不引第三方依赖」. ``scrypt``
would be equally standard, but PBKDF2 is what the issue names first and its cost
is a single tunable number instead of three that interact.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

#: The scheme name stored in front of the hash, so a future change is readable
#: from the file rather than guessed from its shape.
SCHEME = "pbkdf2_sha256"

#: OWASP Password Storage Cheat Sheet, 2023: 600 000 for PBKDF2-HMAC-SHA256.
ITERATIONS = 600_000

#: Salt length. 16 bytes is the smallest size that makes a rainbow table useless
#: per password; more buys nothing a per-password salt does not already have.
SALT_BYTES = 16

#: Shortest accepted password. The issue asks for a standing password and a
#: lockout against guessing; a three-character one makes both pointless. The
#: number is stated here rather than in prose so the refusal, the page and the
#: test cannot disagree.
MIN_LENGTH = 8

#: The cookie's lifetime when the config does not say otherwise (判据 2:默认 30 天).
DEFAULT_SESSION_DAYS = 30

#: Bytes of HMAC kept in the cookie. 16 bytes of a SHA-256 MAC is a 128-bit
#: tag — guessing one is not the weak link in this design.
SESSION_BYTES = 16


class PasswordHashError(ValueError):
    """A stored value this module cannot verify.

    Named rather than answered with ``False``: "the config is broken" and "the
    password is wrong" are different facts, and a login form that renders the
    second for the first sends the operator looking for a typo that is not there.
    """


def policy_problem(plain) -> str:
    """Why ``plain`` may not be a password; ``""`` when it may.

    Only length is refused. A composition rule ("one digit, one symbol") narrows
    the search space for a guesser as much as it widens the user's, so it is not
    enforced here on purpose.
    """
    text = str(plain or "")
    if len(text) < MIN_LENGTH:
        return f"密码至少 {MIN_LENGTH} 个字符（实际 {len(text)} 个）；长口令比短口令安全"
    return ""


def hash_password(plain: str) -> str:
    """``plain`` as a storable hash. Never reversible, never logged."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", str(plain).encode("utf-8"), salt,
                                 ITERATIONS)
    return (f"{SCHEME}${ITERATIONS}$"
            f"{base64.b64encode(salt).decode('ascii')}$"
            f"{base64.b64encode(digest).decode('ascii')}")


def _parse(stored) -> tuple[int, bytes, bytes]:
    """``(iterations, salt, digest)``, or :class:`PasswordHashError`.

    The refusal names the **shape** it found and never the value: the string is a
    hash rather than a secret, but a message that echoes it is still a message
    that ends up pasted into an issue.
    """
    text = str(stored or "")
    parts = text.split("$")
    if len(parts) != 4:
        raise PasswordHashError(
            "password_hash 形状不对：应是 pbkdf2_sha256$<迭代>$<盐>$<摘要>，"
            f"实际有 {len(parts)} 段")
    scheme, raw_iterations, raw_salt, raw_digest = parts
    if scheme != SCHEME:
        raise PasswordHashError(f"password_hash 的算法是 {scheme!r}，本版本只认 {SCHEME}")
    try:
        iterations = int(raw_iterations)
        salt = base64.b64decode(raw_salt, validate=True)
        want = base64.b64decode(raw_digest, validate=True)
    except (ValueError, TypeError):
        raise PasswordHashError("password_hash 的迭代数或盐／摘要不是合法 base64/整数") from None
    if iterations < 1 or not salt or not want:
        raise PasswordHashError("password_hash 的迭代数、盐或摘要为空")
    return iterations, salt, want


def verify(plain, stored) -> bool:
    """Whether ``plain`` matches the stored hash. Raises on a broken ``stored``."""
    iterations, salt, want = _parse(stored)
    got = hashlib.pbkdf2_hmac("sha256", str(plain or "").encode("utf-8"), salt,
                              iterations)
    return hmac.compare_digest(got, want)


def _key(stored: str) -> bytes:
    """The MAC key derived from the stored hash.

    A separate SHA-256 rather than the raw hash string: the key is then a fixed
    length whatever the stored form is, and a scheme change does not silently
    change how sessions are signed.
    """
    return hashlib.sha256(str(stored).encode("utf-8")).digest()


def session_token(stored: str, expires_at: int) -> str:
    """The cookie value for a session that ends at ``expires_at`` (epoch seconds)."""
    stamp = str(int(expires_at))
    mac = hmac.new(_key(stored), stamp.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{stamp}.{mac[:SESSION_BYTES * 2]}"


def session_valid(value, stored, *, now: float | None = None) -> bool:
    """Whether ``value`` is an unexpired cookie signed by ``stored``.

    Every malformed form answers ``False`` rather than raising: the value arrives
    from a browser and may be anything at all. The comparison is
    :func:`hmac.compare_digest`, so the answer does not leak how much of a guess
    was right.
    """
    text = str(value or "")
    if not text or "." not in text:
        return False
    stamp, _, mac = text.partition(".")
    try:
        expires = int(stamp)
    except ValueError:
        return False
    if expires <= int(now if now is not None else time.time()):
        return False
    expected = session_token(stored, expires).partition(".")[2]
    return hmac.compare_digest(mac, expected)


def equal(one, other) -> bool:
    """Constant-time string comparison for the form nonce.

    ``==`` on a nonce is a timing oracle in principle; the login form is
    loopback-only, but the same helper costs nothing and keeps the two secrets on
    this page — the nonce and the password — compared the same way.
    """
    return hmac.compare_digest(str(one or ""), str(other or ""))


def expiry(days: int, *, now: float | None = None) -> int:
    """Epoch second a session set now ends at."""
    return int(now if now is not None else time.time()) + int(days) * 86400


__all__ = [
    "DEFAULT_SESSION_DAYS",
    "ITERATIONS",
    "MIN_LENGTH",
    "SCHEME",
    "SESSION_BYTES",
    "PasswordHashError",
    "equal",
    "expiry",
    "hash_password",
    "policy_problem",
    "session_token",
    "session_valid",
    "verify",
]
