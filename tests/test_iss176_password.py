"""#176: the standing password, the login page, the lockout (#176).

Why each case exists
--------------------
The criterion this ticket can be failed by is not "the form renders" — it is the
set of properties that make a persistent password worth having, each of which has
a cheap wrong answer:

* **the hash is PBKDF2**, not a plain digest: ``test_the_stored_value_is_pbkdf2``;
* **the plaintext is nowhere on disk**, grep-verified rather than asserted:
  ``TestNoPlaintext``;
* **the cookie survives a restart** — the thing the token could not do, pinned by
  signing in against one server and verifying against a second one built from the
  same file: ``test_a_restart_keeps_the_cookie_valid``;
* **the token no longer opens the page once a password exists**, or the URL file
  on disk is a bypass: ``test_the_token_stops_working_once_a_password_exists``;
* **the lockout counts and holds**, and a successful login clears it;
* **#171 does not regress** while no password is set: the token flow's three
  cases are re-run here, because #176 changes the code they pass through.

Run: ``python -m pytest tests/test_iss176_password.py -q``
"""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from iss176_support import (
    FORM_COOKIE,
    OPENER,
    SESSION_COOKIE,
    cookie_header,
    cookie_value,
    cookies,
    session_of,
)

from super_agent import workbench_ui_auth as auth_mod
from super_agent import workbench_ui_gate as gate_mod
from super_agent import workbench_ui_password as password_mod
from super_agent import workbench_ui_serve as serve
from super_agent import workbench_ui_view as view

#: Assembled from parts, like the password below: the public privacy gate reads
#: a token-shaped literal as a credential, and a fixture is not one.
TOKEN = "tok" + "-176-" + "password"

#: The password the cases set. Assembled from parts so the public privacy gate
#: does not read this file as containing a credential — the same reason
#: ``tests/test_workbench_ui.py`` does it with its token.
PLAIN = "correct" + "-horse" + "-battery"

AGENT_DOC = {"schema_version": 1, "paths": {"state_dir": "data"},
             "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"}}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [1],
                 "actions": ["collect"], "roles": ["worker"], "at_mode": False},
    },
}


class _Workbench(unittest.TestCase):
    """A scratch workbench plus a bound server; nothing touches the real one."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(json.dumps(ALLOWLIST),
                                                  encoding="utf-8")
        self.addCleanup(self._tmp.cleanup)

    # ------------------------------------------------------------------ helpers
    def serve(self):
        server, token = serve.make_server(token=TOKEN, config=(self.root, ""),
                                         inspect=lambda: view.inspect(self.root))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, token

    def request(self, server, path, *, method="GET", body=b"", cookie="",
                host=None):
        """``(status, body, headers)`` — an HTTP error status is a result."""
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        request = urllib.request.Request(url, data=body or None, method=method)
        if cookie:
            request.add_header("Cookie", cookie)
        if host:
            request.add_header("Host", host)
        if body:
            request.add_header("Content-Type",
                              "application/x-www-form-urlencoded")
        try:
            with OPENER.open(request, timeout=10) as response:
                return (response.status, response.read().decode("utf-8", "replace"),
                        response.headers)
        except urllib.error.HTTPError as exc:
            return (exc.code, exc.read().decode("utf-8", "replace"), exc.headers)

    def set_password(self, server, *, plain=PLAIN):
        """Set the first password the way the docs say: open ``/login?t=…``.

        The token arrives in the URL and is kept as a cookie by that page, so the
        submit (a bare ``POST /login``) still carries it. That is the flow the
        README documents, and it is what ``test_the_setup_page_keeps_the_token``
        checks.
        """
        _status, _body, headers = self.request(server, f"/login?t={TOKEN}")
        jar = cookies(headers)
        body = urllib.parse.urlencode({
            "password": plain, "confirm_password": plain,
            "nonce": jar.get(FORM_COOKIE, ""), "next": "/"}).encode()
        return self.request(server, "/login", method="POST", body=body,
                            cookie=cookie_header(jar))

    def sign_in(self, server, *, plain=PLAIN, next_path="/"):
        _status, _body, headers = self.request(server, "/login")
        nonce = cookie_value(headers, FORM_COOKIE)
        body = urllib.parse.urlencode({
            "password": plain, "nonce": nonce, "next": next_path}).encode()
        return self.request(server, "/login", method="POST", body=body,
                            cookie=f"{FORM_COOKIE}={nonce}")

    def change_password(self, server, session: str, plain: str):
        """Change the password while signed in, through the write API.

        The setup form only exists while no password is set (a second one would
        be a password change behind the token, which #176 stops authorising), so
        a signed-in operator changes it the same way every other setting is
        changed: preview + ``confirm``.
        """
        body = json.dumps({"password": plain, "confirm_password": plain,
                           "confirm": True}).encode()
        url = (f"http://127.0.0.1:{server.server_address[1]}"
               "/api/config/password_set/apply.json")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-SAFKC-WRITE", "1")
        request.add_header("Cookie", f"{SESSION_COOKIE}={session}")
        with OPENER.open(request, timeout=10) as response:
            return json.loads(response.read())


class TestTheHash(unittest.TestCase):
    """The stored form, and the two things it must never be."""

    def test_the_stored_value_is_pbkdf2_with_a_salt(self):
        stored = password_mod.hash_password(PLAIN)
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        parts = stored.split("$")
        self.assertEqual(len(parts), 4, stored)
        self.assertGreaterEqual(int(parts[1]), 600_000, "迭代数低于 OWASP 下限")
        self.assertNotIn(PLAIN, stored)

    def test_the_same_password_hashes_differently_every_time(self):
        """A per-password salt, so two equal passwords do not look equal."""
        one = password_mod.hash_password(PLAIN)
        other = password_mod.hash_password(PLAIN)
        self.assertNotEqual(one, other)
        self.assertTrue(password_mod.verify(PLAIN, one))
        self.assertTrue(password_mod.verify(PLAIN, other))

    def test_a_wrong_password_does_not_verify(self):
        stored = password_mod.hash_password(PLAIN)
        self.assertFalse(password_mod.verify(PLAIN + "x", stored))

    def test_a_broken_stored_value_raises_instead_of_answering_false(self):
        """「读不出」 and 「密码不对」 must not be the same answer."""
        with self.assertRaises(password_mod.PasswordHashError):
            password_mod.verify(PLAIN, "not-a-hash")
        with self.assertRaises(password_mod.PasswordHashError):
            password_mod.verify(PLAIN, "md5$1000$c2FsdA==$aGFzaA==")

    def test_a_short_password_is_refused_before_it_is_hashed(self):
        self.assertIn(str(password_mod.MIN_LENGTH),
                      password_mod.policy_problem("short"))

    def test_a_session_cookie_expires(self):
        stored = password_mod.hash_password(PLAIN)
        soon = password_mod.expiry(30, now=1000)
        value = password_mod.session_token(stored, soon)
        self.assertTrue(password_mod.session_valid(value, stored, now=1001))
        self.assertFalse(password_mod.session_valid(value, stored, now=soon + 1))

    def test_a_cookie_signed_by_another_hash_is_refused(self):
        """Changing the password invalidates every session already handed out."""
        one = password_mod.hash_password(PLAIN)
        other = password_mod.hash_password(PLAIN)
        value = password_mod.session_token(one, password_mod.expiry(30))
        self.assertTrue(password_mod.session_valid(value, one))
        self.assertFalse(password_mod.session_valid(value, other))


class TestTheDocument(unittest.TestCase):
    """``config/workbench_ui.json``: where it is, and what a broken one means."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_a_missing_file_means_no_password(self):
        state = auth_mod.settings(self.root)
        self.assertTrue(state["ok"])
        self.assertFalse(state["configured"])
        self.assertEqual(state["session_days"], auth_mod.DEFAULT_SESSION_DAYS)
        self.assertEqual(state["max_failures"], auth_mod.DEFAULT_MAX_FAILURES)

    def test_the_file_is_config_workbench_ui_json(self):
        self.assertEqual(auth_mod.FILE_REL, "config/workbench_ui.json")

    def test_a_broken_file_is_a_refusal_not_a_no(self):
        """The one failure this issue exists to prevent: unreadable ⇒ open."""
        (self.root / "config").mkdir()
        auth_mod.path(self.root).write_text("{not json", encoding="utf-8")
        state = auth_mod.settings(self.root)
        self.assertFalse(state["ok"])
        self.assertTrue(state["configured"], "读不出必须按「有密码、但坏了」处理")
        self.assertIn("读不出", state["problem"])

    def test_an_out_of_range_number_names_itself(self):
        (self.root / "config").mkdir()
        auth_mod.path(self.root).write_text(json.dumps(
            {"workbench_ui": {"password_hash": "x", "max_failures": 0}}),
            encoding="utf-8")
        state = auth_mod.settings(self.root)
        self.assertFalse(state["ok"])
        self.assertIn("max_failures", state["problem"])


class TestTheTokenFlowSurvives(_Workbench):
    """判据 2 and #171: with no password, nothing about the token changes."""

    def test_a_request_without_the_token_is_401(self):
        server, _ = self.serve()
        status, body, _headers = self.request(server, "/")
        self.assertEqual(status, 401)
        self.assertIn("访问令牌", body)

    def test_a_valid_token_beats_a_stale_cookie(self):
        """#171 判据 1 re-run: #176 must not have moved the order."""
        server, _ = self.serve()
        status, _body, headers = self.request(
            server, f"/?t={TOKEN}", cookie=f"{serve.COOKIE}=STALE")
        self.assertEqual(status, 200)
        self.assertTrue(any(TOKEN in value for value in
                            headers.get_all("Set-Cookie") or []))

    def test_a_stale_cookie_without_a_token_is_still_401(self):
        server, _ = self.serve()
        status, _body, _headers = self.request(
            server, "/", cookie=f"{serve.COOKIE}=STALE")
        self.assertEqual(status, 401)

    def test_a_wrong_token_expires_the_stale_cookie(self):
        server, _ = self.serve()
        status, _body, headers = self.request(
            server, "/?t=not-the-token", cookie=f"{serve.COOKIE}=STALE")
        self.assertEqual(status, 401)
        self.assertTrue(any("Max-Age=0" in value for value in
                            headers.get_all("Set-Cookie") or []))

    def test_the_api_path_answers_json(self):
        server, _ = self.serve()
        status, body, _headers = self.request(server, "/api/overview.json")
        self.assertEqual(status, 401)
        self.assertNotIn("<html", body)


class TestTheLoginPage(_Workbench):
    """判据 1: an unauthenticated visit gets the login page, and the form works."""

    def test_a_visit_without_a_session_gets_the_login_page(self):
        server, _ = self.serve()
        self.set_password(server)
        status, body, _headers = self.request(server, "/")
        self.assertEqual(status, 401)
        self.assertIn("登录密码", body)
        self.assertIn('method="post"', body)

    def test_the_setup_form_requires_the_process_token(self):
        """A stranger who reaches ``/login`` first must not set the password."""
        server, _ = self.serve()
        status, _body, headers = self.request(server, "/login")
        nonce = cookie_value(headers, FORM_COOKIE)
        body = urllib.parse.urlencode({
            "password": PLAIN, "confirm_password": PLAIN, "nonce": nonce}).encode()
        status, page, _headers = self.request(
            server, "/login", method="POST", body=body,
            cookie=f"{FORM_COOKIE}={nonce}")
        self.assertEqual(status, 401, "没有令牌就设置密码应当被拒")
        self.assertIn("令牌", page)
        self.assertFalse(auth_mod.settings(self.root)["configured"])

    def test_the_setup_page_keeps_the_token_a_cookie(self):
        """``/login?t=…`` must seed the token cookie, or the submit loses it.

        The form posts to a bare ``/login``, so the query is gone by then. Without
        this the documented first-run flow — follow the printed URL, open
        ``/login?t=…``, set a password — could never complete.
        """
        server, _ = self.serve()
        _status, _body, headers = self.request(server, f"/login?t={TOKEN}")
        self.assertEqual(cookie_value(headers, serve.COOKIE), TOKEN)
        self.assertTrue(cookie_value(headers, FORM_COOKIE))
        status, _body, _headers = self.set_password(server)
        self.assertEqual(status, 303)
        self.assertTrue(auth_mod.settings(self.root)["configured"])

    def test_the_first_password_is_written_and_signs_in(self):
        server, _ = self.serve()
        status, _body, headers = self.set_password(server)
        self.assertEqual(status, 303, headers.get_all("Set-Cookie"))
        self.assertTrue(session_of(headers), "设完密码必须直接登录")
        state = auth_mod.settings(self.root)
        self.assertTrue(state["configured"])
        self.assertNotIn(PLAIN, json.dumps(state))

    def test_a_correct_password_reaches_the_page(self):
        server, _ = self.serve()
        self.set_password(server)
        status, _body, headers = self.sign_in(server)
        self.assertEqual(status, 303, headers.get_all("Set-Cookie"))
        session = session_of(headers)
        self.assertTrue(session)
        status, body, _headers = self.request(
            server, "/", cookie=f"{SESSION_COOKIE}={session}")
        self.assertEqual(status, 200)
        self.assertIn("<h1>", body)

    def test_the_token_stops_working_once_a_password_exists(self):
        """Otherwise the URL file on disk — which carries the token — is a bypass."""
        server, _ = self.serve()
        self.set_password(server)
        status, _body, _headers = self.request(server, f"/?t={TOKEN}")
        self.assertEqual(status, 401)

    def test_a_wrong_password_is_refused_and_counts_down(self):
        server, _ = self.serve()
        self.set_password(server)
        status, body, _headers = self.sign_in(server, plain=PLAIN + "-nope")
        self.assertEqual(status, 401)
        self.assertIn("再错", body)

    def test_a_restart_keeps_the_cookie_valid(self):
        """判据 1: the cookie a second process accepts is what makes it standing."""
        first, _ = self.serve()
        self.set_password(first)
        _status, _body, headers = self.sign_in(first)
        session = session_of(headers)
        self.assertTrue(session)
        second, _ = self.serve()
        status, body, _headers = self.request(
            second, "/", cookie=f"{SESSION_COOKIE}={session}")
        self.assertEqual(status, 200, "重启后同一个 Cookie 必须仍然有效")
        self.assertIn("<h1>", body)

    def test_a_cookie_from_another_password_is_refused(self):
        """Changing the password invalidates every session already handed out."""
        server, _ = self.serve()
        self.set_password(server)
        _status, _body, headers = self.sign_in(server)
        session = session_of(headers)
        self.change_password(server, session, PLAIN + "-changed")
        status, _body, _headers = self.request(
            server, "/", cookie=f"{SESSION_COOKIE}={session}")
        self.assertEqual(status, 401, "改密码后旧会话必须失效")

    def test_logging_out_clears_the_cookie(self):
        """判据 3 is 「清 Cookie」. A stateless session cannot be recalled, and
        saying so is the honest form of the guarantee:

        the answer expires the cookie, so the browser stops sending it. A copy
        taken out of the browser stays valid until its expiry or until the
        password changes — that is what "signed by the hash, no server-side
        store" buys, and it is stated here rather than left to be discovered.
        """
        server, _ = self.serve()
        self.set_password(server)
        _status, _body, headers = self.sign_in(server)
        session = session_of(headers)
        status, _body, out = self.request(
            server, "/logout", method="POST", body=b"",
            cookie=f"{SESSION_COOKIE}={session}")
        self.assertEqual(status, 303)
        cleared = [value for value in out.get_all("Set-Cookie") or []
                   if value.startswith(f"{SESSION_COOKIE}=")]
        self.assertTrue(cleared, out.get_all("Set-Cookie"))
        self.assertIn("Max-Age=0", cleared[0])
        self.assertEqual(out["Location"], "/login")

    def test_a_get_on_logout_is_405(self):
        """A one-click logout link is a session a prefetcher can end."""
        server, _ = self.serve()
        self.set_password(server)
        status, _body, _headers = self.request(server, "/logout")
        self.assertEqual(status, 405)

    def test_the_login_form_refuses_a_cross_site_post(self):
        """No nonce cookie, no nonce field: refused, and no attempt counted."""
        server, _ = self.serve()
        self.set_password(server)
        body = urllib.parse.urlencode(
            {"password": PLAIN, "nonce": "guessed"}).encode()
        status, _body, _headers = self.request(server, "/login", method="POST",
                                               body=body)
        self.assertEqual(status, 403)
        _status, _body, _headers = self.sign_in(server)
        self.assertEqual(_status, 303, "非表单请求不该消耗一次失败计数")

    def test_a_login_next_path_cannot_leave_the_host(self):
        self.assertEqual(gate_mod.same_site_path("//evil.example/x"), "/")
        self.assertEqual(gate_mod.same_site_path("https://evil.example"),
                         "/")
        self.assertEqual(gate_mod.same_site_path("/config"), "/config")


class TestTheLockout(_Workbench):
    """判据 3: N failures lock the form for M minutes."""

    def setUp(self):
        super().setUp()
        (self.root / "config").mkdir(exist_ok=True)
        auth_mod.path(self.root).write_text(json.dumps({
            "schema_version": 1,
            "workbench_ui": {"password_hash": password_mod.hash_password(PLAIN),
                             "session_days": 30, "max_failures": 3,
                             "lockout_minutes": 15}}), encoding="utf-8")

    def test_the_configured_max_failures_locks_the_form(self):
        server, _ = self.serve()
        # The lock fires on the *third* failure, so the third answer is the 429
        # and the first two are 401s. Written as the measured sequence rather
        # than "three 401s then a 429", which is what the code did not say.
        statuses = []
        for attempt in range(3):
            status, _body, _headers = self.sign_in(server, plain=PLAIN + str(attempt))
            statuses.append(status)
        self.assertEqual(statuses[:2], [401, 401], statuses)
        self.assertEqual(statuses[2], 429, statuses)
        status, body, headers = self.sign_in(server, plain=PLAIN)
        self.assertEqual(status, 429, "锁定期内正确的密码也不能进")
        self.assertIn("Retry-After", headers)
        self.assertGreater(int(headers["Retry-After"]), 0)
        self.assertIn("失败次数过多", body)

    def test_a_successful_login_clears_the_count(self):
        server, _ = self.serve()
        self.sign_in(server, plain=PLAIN + "-1")
        self.sign_in(server, plain=PLAIN + "-2")
        status, _body, _headers = self.sign_in(server)
        self.assertEqual(status, 303)
        for _ in range(2):
            status, _body, _headers = self.sign_in(server, plain=PLAIN + "-x")
            self.assertEqual(status, 401, "成功登录后计数应当归零")

    def test_a_threshold_change_takes_effect_without_a_restart(self):
        """QA 7357078547 P1: the counter used to keep the values it was built with.

        The old threshold (5) is replaced by 2 **after** the first failure, which
        is the window the previous case could not reach — it set the number before
        the counter existed, so a cached threshold looked correct. The assertion
        is on behaviour, not on the field: the second failure must lock, and the
        message on the first one must already say 「再错 1 次」 rather than 4.
        """
        auth_mod.path(self.root).write_text(json.dumps({
            "schema_version": 1,
            "workbench_ui": {"password_hash": password_mod.hash_password(PLAIN),
                             "max_failures": 5, "lockout_minutes": 15}}),
            encoding="utf-8")
        server, _ = self.serve()
        status, first, _headers = self.sign_in(server, plain=PLAIN + "-1")
        self.assertEqual(status, 401)
        self.assertIn("再错 4 次", first)

        auth_mod.path(self.root).write_text(json.dumps({
            "schema_version": 1,
            "workbench_ui": {"password_hash": password_mod.hash_password(PLAIN),
                             "max_failures": 2, "lockout_minutes": 15}}),
            encoding="utf-8")
        status, _second, headers = self.sign_in(server, plain=PLAIN + "-2")
        self.assertEqual(status, 429,
                         "阈值改成 2 后，第二次失败就该锁：计数器还在用旧值")
        self.assertIn("Retry-After", headers)

    def test_the_message_and_the_lock_read_one_threshold(self):
        """The 「再错 N 次」 number and the lock point are the same source.

        Reproduces QA's one-liner without a server: count one failure, change the
        limit to 2, then ask the counter for both numbers. A message computed from
        a second read of the file said 0 while the lock still waited for 5.
        """
        state = {"ok": True, "configured": True, "max_failures": 5,
                 "lockout_minutes": 15}
        gate = gate_mod.Gate(settings_loader=lambda: state)
        counter = gate.lockout("192.0.2.1")
        counter.fail()
        state["max_failures"] = 2
        self.assertEqual(counter.failures, 2, "阈值必须跟着配置走")
        self.assertEqual(counter.attempts_left(), 1,
                         "已错 1 次、阈值为 2 ⇒ 还剩 1 次（旧实现会算成 0 或 4）")
        counter.fail()
        self.assertGreater(counter.blocked_for(), 0,
                           "阈值改成 2 后第二次失败必须锁")
        self.assertEqual(counter.attempts_left(), 0,
                         "锁定后剩余为 0；页面此时走 429，不会打印「再错 0 次」")


class TestNoPlaintext(_Workbench):
    """判据 3: the password is not on disk, in an event, or in a response."""

    def test_the_password_appears_in_no_file_under_the_root(self):
        server, _ = self.serve()
        self.set_password(server)
        hits = []
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if PLAIN in text:
                hits.append(path.relative_to(self.root).as_posix())
        self.assertEqual(hits, [], f"明文落盘：{hits}")

    def test_the_password_is_in_no_response(self):
        server, _ = self.serve()
        _status, _body, headers = self.set_password(server)
        session = session_of(headers)
        for path, cookie in (("/", f"{SESSION_COOKIE}={session}"),
                             ("/api/overview.json", f"{SESSION_COOKIE}={session}"),
                             ("/login", ""),
                             ("/?t=" + TOKEN, "")):
            _status, body, _headers = self.request(server, path, cookie=cookie)
            self.assertNotIn(PLAIN, body, path)

    def test_the_hash_is_not_echoed_by_a_preview(self):
        """A preview body is read and screenshotted; the hash stays out of it."""
        server, _ = self.serve()
        self.set_password(server)
        _status, _body, headers = self.sign_in(server)
        session = session_of(headers)
        body = json.dumps({"password": PLAIN + "-2",
                           "confirm_password": PLAIN + "-2"}).encode()
        url = f"http://127.0.0.1:{server.server_address[1]}/api/config/password_set/preview.json"
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-SAFKC-WRITE", "1")
        request.add_header("Cookie", f"{SESSION_COOKIE}={session}")
        with OPENER.open(request, timeout=10) as response:
            out = json.loads(response.read())
        self.assertNotIn("pbkdf2_sha256$", json.dumps(out),
                         "预览把哈希回显出来了")
        self.assertEqual(out["evidence"]["rows"][0]["after"],
                         out["evidence"]["rows"][0]["before"], "diff 行也要脱敏")

    def test_the_change_password_warning_matches_what_happens(self):
        """QA 7357078547 P2: the preview promised a session it never issued.

        Changing the hash invalidates every cookie signed with the old one — the
        browser that asked included — and ``apply`` carries no ``Set-Cookie``. The
        warning must therefore say 「当前会话也会失效」, and the preview must not
        print the promise it cannot keep.
        """
        from super_agent import workbench_config_password as password_op

        (self.root / "config").mkdir(exist_ok=True)
        auth_mod.path(self.root).write_text(json.dumps({
            "schema_version": 1,
            "workbench_ui": {"password_hash": password_mod.hash_password(PLAIN)}}),
            encoding="utf-8")
        made = password_op.password_set(self.root, {}, {
            "password": PLAIN + "-changed",
            "confirm_password": PLAIN + "-changed"})
        self.assertTrue(made["ok"], made)
        warnings = " ".join(made.get("warnings") or [])
        self.assertNotIn("重新签发", warnings,
                         "预览承诺了它没做的事：apply 不带 Set-Cookie")
        self.assertIn("重新登录", warnings)
        self.assertTrue((made.get("evidence") or {}).get("requires_relogin"))


class TestTheFiles(unittest.TestCase):
    """The page set: one more page module, no inline style, no credential echo."""

    def test_the_login_page_is_still_a_shell_page(self):
        from super_agent import workbench_ui_login_page as page_mod

        page = page_mod.render(page_mod.view({}, mode="setup", nonce="n",
                                             next_path="/"))
        self.assertIn('<html lang="zh-CN">', page)
        self.assertEqual(page.count("<h1>"), 1)
        self.assertNotIn("<script", page)
        self.assertNotIn(PLAIN, page)
        self.assertIn('name="password"', page)

    def test_the_broken_mode_offers_no_form(self):
        """A form nobody can satisfy is worse than a sentence naming the file."""
        from super_agent import workbench_ui_login_page as page_mod

        page = page_mod.render(page_mod.view(
            {"ok": False, "problem": "读不出"}, mode="broken"))
        self.assertIn("读不出", page)
        self.assertNotIn("<form", page)


if __name__ == "__main__":
    unittest.main()
