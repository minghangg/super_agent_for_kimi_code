"""Who may see the page: the token, or the standing password (#176).

Why this module exists
----------------------
``workbench_ui_serve`` was at 297 of its 300 logic lines when this issue arrived,
and "is this request allowed, and what does a refusal look like" is one decision
with three outcomes (allowed, log in, refused). It belongs in its own module
rather than as three more branches in ``do_GET``: the handler asks once per
request and renders what it is told.

The rule, in the order it is applied:

1. **No password configured** — this process's token, exactly as before (#171
   survives untouched: ``?t=`` wins over a stale cookie, and the 401 path expires
   it). That is 判据 2 measured rather than asserted.
2. **A password configured** — the session cookie signed with the stored hash.
   ``?t=`` no longer authorises: it is the bootstrap credential (「首次设置密码前
   可用」), and leaving it valid afterwards would be a password bypass sitting in
   ``workbench_ui.url`` on disk.
3. **A broken password document** — 503 with the reason, never a login form.
   Reading an unreadable hash as "no password" would open the page to whoever is
   at the machine.

The POST half lives in :mod:`super_agent.workbench_ui_login`; this module owns
the per-request decision and the attempt counters.
"""
from __future__ import annotations

import json
import secrets
import threading
from typing import NamedTuple
from urllib.parse import parse_qs

from . import workbench_ui_auth as auth_mod
from . import workbench_ui_cookie as cookie_mod
from . import workbench_ui_lockout as lockout_mod
from . import workbench_ui_password as password_mod

#: Where the form posts, and where logging out goes. One spelling each, shared
#: with the page module so a rename cannot leave half a route behind.
LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"

#: The form fields. ``nonce`` is the CSRF echo: ``SameSite=Strict`` keeps our
#: cookie out of a cross-site POST, so a request carrying the matching value both
#: ways came from a page this process rendered.
NONCE_FIELD = "nonce"
PASSWORD_FIELD = "password"
CONFIRM_FIELD = "confirm_password"
NEXT_FIELD = "next"

#: Where a client is sent back to after logging in. Only a same-site path: an
#: open redirect from a login form is how a password page becomes a phishing hop.
DEFAULT_NEXT = "/"


class Answer(NamedTuple):
    """What the handler should send: status, body, content type, extra headers."""

    status: int
    body: str
    ctype: str
    extra: dict


def same_site_path(raw) -> str:
    """``raw`` when it is a path on this host, else :data:`DEFAULT_NEXT`.

    ``//evil.example`` and ``https://…`` are refused: a browser reads the first
    as a protocol-relative URL and follows it off the machine.
    """
    text = str(raw or "").strip()
    if not text.startswith("/") or text.startswith("//") or "\\" in text:
        return DEFAULT_NEXT
    return text


def html(status: int, body: str, extra: dict | None = None) -> Answer:
    return Answer(status, body, "text/html; charset=utf-8", dict(extra or {}))


def json_answer(status: int, payload: dict, extra: dict | None = None) -> Answer:
    return Answer(status, json.dumps(payload, ensure_ascii=False, indent=2,
                                     sort_keys=True, default=str),
                  "application/json; charset=utf-8", dict(extra or {}))


def host_refused() -> Answer:
    """The 421 body. Re-exported so the handler's Host gate holds no wording of
    its own — one sentence, wherever a foreign Host is turned away."""
    return json_answer(421, {"error": "host not allowed",
                             "detail": "只回答 loopback 的 Host"})


def read_only_refused() -> Answer:
    """The 405 body for a verb this service offers nothing for."""
    return json_answer(405, {"error": "read-only surface",
                             "detail": "本页只接受 GET（写操作只有 POST 的 /api/config/...）"})


def is_api(path: str) -> bool:
    """Whether ``path`` asked for JSON. ``/api/`` is the one rule both halves use."""
    return str(path or "").startswith("/api/")


def configured(server) -> bool:
    """Whether a standing password exists. A broken document is **not** a no.

    A reader that answered ``False`` for a document it could not parse would
    print the reassuring "再设一次就好" line about a file somebody has to fix.
    Moved here from ``workbench_ui_serve`` in #181: it reads nothing but a gate,
    and that module was over the target.
    """
    gate = getattr(server, "gate", None)
    if gate is None:
        return False
    state = gate.settings()
    return bool(state.get("configured") or not state.get("ok"))


class Gate:
    """One server's authentication state: the settings, the counters, the nonce.

    ``settings_loader`` answers :func:`workbench_ui_auth.settings` for the
    deployment this server was bound to. It is called **per request** so a
    password saved through the page takes effect without a restart: the file is
    the source, not a snapshot taken at bind time.
    """

    def __init__(self, config=(None, ""), settings_loader=None, *, clock=None) -> None:
        #: ``config`` is ``(root, problem)``; a bare path is accepted because most
        #: tests and the manual entry have a root and nothing to say about it.
        root, problem = config if isinstance(config, tuple) else (config, "")
        self.root, self.root_problem = root, str(problem or "")
        #: Why ``root`` is missing, when it is (#194 QA P0-2). Statements of
        #: absence are **not** interchangeable: "this deployment has no password"
        #: and "this process cannot find the deployment" both look like an empty
        #: root, and answering the first for the second offers a setup form whose
        #: submit raises ``Path(None)``. Non-empty here means 503 with this text.
        #: The default loader reads the gate's own root. A default that read
        #: ``None`` (the "no deployment" answer) made every password look unset,
        #: which is the failure that opens the page to anyone — caught by
        #: ``tests/test_iss176_password.py`` before it shipped.
        root = self.root
        self._load = settings_loader or (lambda: auth_mod.settings(root))
        self._clock = clock
        self._lockouts: dict[str, lockout_mod.Lockout] = {}
        self._counters_lock = threading.Lock()
        #: The ``safkc_wb_form`` value this process hands out. Fixed per process
        #: and not per client: the cookie already scopes it to one browser, and a
        #: per-client value would need a store with its own eviction rule.
        self.nonce = secrets.token_urlsafe(18)

    # ---------------------------------------------------------------- helpers
    def settings(self) -> dict:
        return self._load()

    def lockout(self, client: str) -> lockout_mod.Lockout:
        """The counter for one client address, bound to the live configuration.

        The counter is created once per client, but its **thresholds are read
        through a provider** — not copied in — so
        ``config/workbench_ui.json`` staying editable is a property of one
        readable source rather than of a refresh step someone must remember. A
        counter that kept the values it was built with made the limit a snapshot
        while the refusal message used the live file: 「再错 0 次将锁定」 and then
        three more accepted attempts (QA cid 7357078547 P1).

        The recorded failure count is untouched: an operator who lowers the limit
        expects the failures already counted to count, and one who raises it does
        not reopen a door that is currently shut.
        """
        with self._counters_lock:
            found = self._lockouts.get(client)
            if found is None:
                kwargs = {"thresholds": self._thresholds}
                if self._clock is not None:
                    kwargs["clock"] = self._clock
                found = lockout_mod.Lockout(**kwargs)
                self._lockouts[client] = found
            return found

    def _thresholds(self) -> tuple[int, float]:
        """``(max_failures, lockout_minutes)`` from the file, asked per use."""
        state = self.settings()
        return (state.get("max_failures") or lockout_mod.DEFAULT_FAILURES,
                state.get("lockout_minutes") or lockout_mod.DEFAULT_MINUTES)

    def client(self, handler) -> str:
        """The attempt counter's key. Loopback only, so the peer address is it."""
        try:
            return str(handler.client_address[0])
        except (AttributeError, IndexError, TypeError):
            return "?"

    def session_value(self, state: dict) -> str:
        """The cookie a successful login sets for ``state``."""
        return password_mod.session_token(
            state["hash"],
            password_mod.expiry(int(state.get("session_days") or 30)))

    # ------------------------------------------------------------- decision
    def authorise(self, handler, path: str, query: str) -> Answer | None:
        """``None`` when the request may proceed; an answer to send otherwise."""
        if self.root_problem:
            # #194 QA P0-2: an unresolved root is a refusal, not "no password".
            # Mode ``broken`` renders the reason; the setup form would accept input
            # and then raise inside ``Path(None)``.
            return self.unavailable(path, {"ok": False, "problem": self.root_problem})
        state = self.settings()
        if not state.get("ok"):
            return self.unavailable(path, state)
        if not state.get("configured"):
            return self._token_or_refuse(handler, path, query)
        cookie = cookie_mod.values(handler.headers.get("Cookie") or "").get(
            cookie_mod.SESSION)
        if password_mod.session_valid(cookie, state["hash"]):
            return None
        return self._login_required(path, query)

    def token_ok(self, handler, query: str) -> bool:
        """Whether the request carries this process's token (``?t=`` or cookie).

        ``?t=`` first and the cookie second — the #171 order, kept in one place
        now that two callers ask (the page gate, and the first-password form,
        which must not let a stranger set a password nobody authorised).
        """
        want = getattr(handler.server, "token", "")
        if not want:
            return True                       # no token configured: tests only
        declared = (parse_qs(query or "").get("t") or [""])[0]
        if declared and secrets.compare_digest(str(declared), str(want)):
            return True
        cookie = cookie_mod.values(handler.headers.get("Cookie") or "").get(
            cookie_mod.COOKIE)
        return bool(cookie) and secrets.compare_digest(cookie, str(want))

    def _token_or_refuse(self, handler, path: str, query: str) -> Answer | None:
        """判据 2: the per-start token, unchanged, including the #171 order."""
        from . import workbench_ui_page as page_mod

        want = getattr(handler.server, "token", "")
        if not want or self.token_ok(handler, query):
            return None
        stale = cookie_mod.clear_header()
        if is_api(path):
            return json_answer(401, {"error": "token required",
                                     "detail": "需要本进程的访问令牌 ?t=<token>"}, stale)
        return html(401, page_mod.render_token_form("这个页面需要本进程的访问令牌。"),
                    stale)

    def _login_required(self, path: str, query: str) -> Answer:
        from . import workbench_ui_login_page as login_page

        if is_api(path):
            return json_answer(401, {"error": "password required",
                                     "detail": "这个部署设了登录密码：先登录再访问 API"})
        wanted = (parse_qs(query or "").get(NEXT_FIELD) or [""])[0] or path
        return html(401, login_page.render(login_page.view(
            self.settings(), mode="login", next_path=same_site_path(wanted))))

    def unavailable(self, path: str, state: dict) -> Answer:
        """503 with the reason. Public: the login module answers the same way."""
        from . import workbench_ui_login_page as login_page

        problem = str(state.get("problem") or "密码配置读不出")
        if is_api(path):
            return json_answer(503, {"error": "auth_unconfigured", "detail": problem})
        return html(503, login_page.render(login_page.view(
            state, mode="broken")))

    # ---------------------------------------------------------------- routes
    def pre_checked(self, handler, verb: str, parts) -> Answer | None:
        """Everything a request must pass before a route is looked up.

        ``None`` means "proceed". Otherwise the answer is either the pre-auth
        route (``/login``, ``/logout``) or an authentication refusal — and on the
        writing verb the body is drained first, because a refusal that closes
        while the body is in flight makes the *client* see a reset rather than a
        status line.

        One method for both verbs on purpose: the handler used to spell "then
        intercept, then authorise" twice, and the two copies would drift about
        which comes first.
        """
        from . import workbench_ui_drain as drain_mod

        answer = self.intercept(handler, verb, parts)
        if answer is not None:
            return answer
        refused = self.authorise(handler, parts.path, parts.query)
        if refused is not None and verb != "GET":
            drain_mod.drain_body(handler)
        return refused

    def intercept(self, handler, verb: str, parts) -> Answer | None:
        """Answer ``/login`` and ``/logout`` before authentication, or ``None``.

        These two are the only routes that may not sit behind the gate: a login
        page behind a login page is a loop nobody can leave, and a logout that
        first demands the session it is clearing is one nobody can use after
        losing the password. Everything else goes through :meth:`authorise`.
        """
        from . import workbench_ui_login as login_mod

        path = parts.path
        if path == LOGIN_PATH:
            if verb == "GET":
                return self.login_page(handler, parts.query)
            body, refusal = login_mod.read_form(handler)
            if refusal is not None:
                return refusal
            return self.submit(handler, body)
        if path == LOGOUT_PATH:
            if verb != "POST":
                return Answer(405, "", "text/plain; charset=utf-8",
                              {"Allow": "POST"})
            login_mod.drain(handler)
            return self.logout()
        return None

    def login_page(self, handler, query: str) -> Answer:
        """``GET /login`` — the form, plus the nonce cookie that makes POST work.

        When the query carries a valid token this also seeds the token cookie.
        That is what makes the documented way in work: the setup form's action is
        a bare ``POST /login``, so the query does not survive the submit, and
        without the cookie the operator following ``/login?t=…`` could not set
        the first password at all. The cookie is the same one ``/?t=`` seeds; the
        token itself is never rendered into the page.
        """
        from . import workbench_ui_login_page as login_page

        if self.root_problem:
            # Same refusal as ``authorise``: ``/login`` sits ahead of the gate, so
            # the unresolved-root answer has to be repeated here or this one route
            # would still offer a setup form that cannot work (#194 QA P0-2).
            return html(503, login_page.render(login_page.view(
                {"ok": False, "problem": self.root_problem}, mode="broken")))
        state = self.settings()
        if not state.get("ok"):
            return html(503, login_page.render(login_page.view(state, mode="broken")))
        mode = "login" if state.get("configured") else "setup"
        query_fields = parse_qs(query or "")
        wanted = (query_fields.get(NEXT_FIELD) or [""])[0]
        message = str((query_fields.get("msg") or [""])[0])
        page = login_page.render(login_page.view(
            state, mode=mode, next_path=same_site_path(wanted), nonce=self.nonce,
            message=message))
        cookies = [cookie_mod.form_header(self.nonce)["Set-Cookie"]]
        if self.token_ok(handler, query):
            cookies.append(cookie_mod.token_header(handler.server.token)["Set-Cookie"])
        return html(200, page, {"Set-Cookie": cookies})

    def logout(self) -> Answer:
        """``POST /logout`` — drop the session; the next visit asks again."""
        return Answer(303, "", "text/plain; charset=utf-8",
                      {"Location": LOGIN_PATH, **cookie_mod.session_clear()})

    def submit(self, handler, body: bytes) -> Answer:
        """``POST /login`` — the verification half lives in the login module."""
        from . import workbench_ui_login as login_mod

        return login_mod.submit(self, handler, body)


__all__ = [
    "CONFIRM_FIELD",
    "DEFAULT_NEXT",
    "LOGIN_PATH",
    "LOGOUT_PATH",
    "NEXT_FIELD",
    "NONCE_FIELD",
    "PASSWORD_FIELD",
    "Answer",
    "Gate",
    "html",
    "is_api",
    "json_answer",
    "same_site_path",
]
