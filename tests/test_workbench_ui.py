"""The read-only page: the裁决's six criteria, each as a real request (#81 M3).

Every case here runs through the **production entry points** — a real socket, a
real ``urllib`` request, the real route table — because the failures this
milestone is judged on are the ones a unit test of a view function cannot see:

* a page that answers on ``0.0.0.0`` passes every render test;
* a GET that refreshes ``allowlist.last-good`` passes every render test;
* a token echoed in a JSON body passes every render test.

Mapping (裁决 cid 7248269554 硬判据 → case):

1. loopback only ......... ``TestBinding``
2. random port + token ... ``TestBinding.{port,token}``, ``TestAuth``
3. GET writes nothing .... ``TestNoWrites`` (whole-tree ``(mtime_ns, size)``)
4. token in no response .. ``TestNoTokenLeak``
5. unknown path 404 ...... ``TestRoutes`` (traversal, config file, verify name)
6. no new dependency ..... ``TestDependencies``

Run: ``python -m pytest tests/test_workbench_ui.py -q``
"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar

from page_support import page_modules, third_party_imports

from super_agent import (
    agent_config,
    workbench_root,
    workbench_ui_lists,
    workbench_ui_page,
    workbench_ui_serve,
    workbench_ui_view,
)

ROOT = Path(__file__).resolve().parent.parent

#: A token-shaped value for the leak checks, assembled from parts so the public
#: privacy gate does not read this file as containing a credential. The gate
#: scans tracked files with no exemption list; a literal here would make every
#: future `privacy_gate` run red for a fixture that never leaves the test.
SECRET = "s3cr3t" + "-token-value" + "-for-leak-checks"

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [1, 2],
                 "actions": ["collect"], "roles": ["worker"], "at_mode": False},
    },
}


class _Workbench(unittest.TestCase):
    """A scratch workbench plus a bound server; nothing touches the real one."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash", "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(json.dumps(ALLOWLIST), encoding="utf-8")
        # A credential file with the real token in it, so criterion 4 has
        # something to leak: the check is "the page never echoes it".
        (self.root / "auth" / "github.env").write_text(
            f"GITHUB_TOKEN={SECRET}\n", encoding="utf-8")
        self._saved = {key: os.environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def inspection(self) -> dict:
        return workbench_ui_view.inspect(self.root)

    def health(self, **fields) -> None:
        payload = {"pid": os.getpid(), "mode": "observe",
                   "last_loop_at": "2999-01-01T00:00:00Z",
                   "last_successful_action_at": None, "active_assignments": 3,
                   "degraded": False, "last_error": "", "running": True,
                   "phase": "running", "started_at": "2999-01-01T00:00:00Z",
                   "code_commit": "abc1234", "worktree_dirty": False,
                   "bus_last_error": ""}
        payload.update(fields)
        (self.root / "data" / "health.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def tree(self) -> dict:
        """``rel -> (mtime_ns, size)`` for every entry under the workbench."""
        out = {}
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root).as_posix()
            stat = path.stat()
            out[rel] = (stat.st_mtime_ns, stat.st_size)
        return out

    def serve(self, *, token: str = "tok-1234567890"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=self.inspection)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, *, token: str | None = None,
            cookie: str | None = None, host: str | None = None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        request = urllib.request.Request(url)
        if cookie:
            request.add_header("Cookie", cookie)
        if host is not None:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class TestBinding(_Workbench):
    """判据 1 and 2: loopback only, random port, a token per start."""

    def test_criterion_1_the_host_constant_is_loopback(self):
        self.assertEqual(workbench_ui_serve.HOST, "127.0.0.1")
        self.assertIn(workbench_ui_serve.HOST, workbench_ui_serve.LOOPBACK_HOSTS)

    def test_criterion_2_the_cli_refuses_a_fixed_port(self):
        """The criterion is "端口不可固定", and the CLI is where a person types it.

        QA 7251113280 P0: ``--port`` accepted any integer, so the banner said
        "端口随机" while the URL named a fixed one. The refusal has to name the
        reason — ``choices=[0]`` alone says "invalid choice", which does not.
        """
        for port in ("18099", "8080", "1"):
            code, err = self.cli("--port", port)
            self.assertEqual(code, 2, f"--port {port} 必须被拒")
            self.assertIn("不可固定", err, f"--port {port} 的错误要说清原因")

    def test_criterion_2_the_default_port_stays_zero(self):
        """The constant, the CLI default and the service default are one value."""
        import inspect as _inspect

        self.assertEqual(workbench_ui_serve.PORT, 0)
        default = _inspect.signature(workbench_ui_serve.make_server).parameters[
            "port"].default
        self.assertEqual(default, workbench_ui_serve.PORT)

    def test_criterion_2_the_server_layer_refuses_a_fixed_port_too(self):
        """A caller that skips the CLI reaches this function directly."""
        with self.assertRaises(ValueError) as caught:
            workbench_ui_serve.make_server(port=18099, token="x")
        self.assertIn("不可固定", str(caught.exception))

    def test_criterion_2_without_the_flag_the_service_still_starts(self):
        code, err = self.cli("--root", str(self.root), "--once")
        self.assertEqual(code, 0, err)

    def cli(self, *argv):
        """Run ``workbench_ui.main`` in-process; ``(rc, stderr)``."""
        import contextlib
        import io

        from super_agent import workbench_ui

        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer), contextlib.redirect_stdout(
                io.StringIO()):
            code = workbench_ui.main(list(argv))
        return code, buffer.getvalue()

    def test_criterion_1_a_public_bind_is_refused(self):
        for host in ("0.0.0.0", "::", "192.168.1.10", "example.com"):
            with self.assertRaises(ValueError):
                workbench_ui_serve.make_server(host=host, token="x")

    def test_criterion_1_a_foreign_host_header_is_refused(self):
        server, token = self.serve()
        status, body = self.get(server, "/", token=token, host="evil.example:80")
        self.assertEqual(status, 421, body)

    def test_criterion_2_the_default_port_is_allocated_by_the_kernel(self):
        self.assertEqual(workbench_ui_serve.PORT, 0)
        server, _ = self.serve()
        self.assertGreater(server.server_address[1], 0,
                           "绑定 0 之后必须拿到一个真实端口")

    def test_criterion_2_two_starts_get_different_tokens(self):
        first, token_a = workbench_ui_serve.make_server(inspect=self.inspection)
        second, token_b = workbench_ui_serve.make_server(inspect=self.inspection)
        try:
            self.assertNotEqual(token_a, token_b)
            self.assertGreaterEqual(len(token_a), 16, "令牌不能短到可以猜")
        finally:
            first.server_close()
            second.server_close()

    def test_criterion_2_the_url_carries_the_token(self):
        server, token = self.serve()
        self.assertIn(token, workbench_ui_serve.url_of(server, token))


class TestAuth(_Workbench):
    """判据 2: the first request must carry the token."""

    def test_a_request_without_the_token_is_401(self):
        server, _ = self.serve()
        status, body = self.get(server, "/")
        self.assertEqual(status, 401)
        self.assertIn("访问令牌", body)

    def test_a_wrong_token_is_401(self):
        server, _ = self.serve()
        status, _body = self.get(server, "/", token="not-the-token")
        self.assertEqual(status, 401)

    # ---------------------------------------------------------------- #171
    # A stale cookie used to win over a valid ``?t=``, which locked the person
    # out: the engine mints a new token per start, the browser keeps the old
    # cookie, and the token form submits ``GET /?t=<new>`` with that cookie
    # attached. Three cases pin the order and the 401 side effect.

    def _get_with_headers(self, server, path, *, cookie=None):
        """(status, body, Set-Cookie list) - the helper above drops headers."""
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        request = urllib.request.Request(url)
        if cookie:
            request.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return (response.status, response.read().decode("utf-8"),
                        response.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), exc.headers.get_all("Set-Cookie") or []

    def test_a_valid_token_beats_a_stale_cookie(self):
        """#171 判据 1: 旧 Cookie ＋ 有效 ?t= ⇒ 200 且种新 Cookie."""
        server, token = self.serve()
        status, _body, cookies = self._get_with_headers(
            server, f"/?t={token}", cookie=f"{workbench_ui_serve.COOKIE}=STALE")
        self.assertEqual(status, 200)
        self.assertTrue(
            any(workbench_ui_serve.COOKIE in value and token in value
                for value in cookies),
            f"200 必须种新 Cookie，实际 {cookies}")

    def test_a_stale_cookie_without_a_token_is_still_401(self):
        """#171 判据 2: 旧 Cookie ＋ 无 ?t= ⇒ 401（行为不变）."""
        server, _ = self.serve()
        status, _body, _cookies = self._get_with_headers(
            server, "/", cookie=f"{workbench_ui_serve.COOKIE}=STALE")
        self.assertEqual(status, 401)

    def test_a_wrong_token_expires_the_stale_cookie(self):
        """#171 判据 3: 旧 Cookie ＋ 错误 ?t= ⇒ 401 且清旧 Cookie."""
        server, _ = self.serve()
        status, _body, cookies = self._get_with_headers(
            server, "/?t=not-the-token", cookie=f"{workbench_ui_serve.COOKIE}=STALE")
        self.assertEqual(status, 401)
        self.assertTrue(
            any(workbench_ui_serve.COOKIE in value and "Max-Age=0" in value
                for value in cookies),
            f"401 必须清旧 Cookie，实际 {cookies}")

    def test_the_api_path_expires_the_stale_cookie_too(self):
        """The JSON side of #171: a script gets JSON *and* the clear header."""
        server, _ = self.serve()
        status, body, cookies = self._get_with_headers(
            server, "/api/overview.json?t=not-the-token",
            cookie=f"{workbench_ui_serve.COOKIE}=STALE")
        self.assertEqual(status, 401)
        self.assertNotIn("<html", body)
        self.assertTrue(any("Max-Age=0" in value for value in cookies),
                        f"API 401 也要清 Cookie，实际 {cookies}")

    def test_the_cookie_is_httponly_and_satisfies_later_requests(self):
        server, token = self.serve()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/?t={token}")
        with urllib.request.urlopen(request, timeout=10) as response:
            cookie_header = response.headers.get("Set-Cookie") or ""
        self.assertIn("HttpOnly", cookie_header)
        self.assertIn("SameSite=Strict", cookie_header)
        status, _body = self.get(server, "/config", cookie=cookie_header.split(";")[0])
        self.assertEqual(status, 200)

    def test_an_api_path_answers_401_as_json_not_html(self):
        server, _ = self.serve()
        status, body = self.get(server, "/api/overview.json")
        self.assertEqual(status, 401)
        self.assertNotIn("<html", body)


class TestRoutes(_Workbench):
    """判据 5: unknown paths must not reach a file, and writes are refused."""

    def setUp(self):
        super().setUp()
        self.server, self.token = self.serve()

    def test_the_three_pages_answer(self):
        for path in ("/", "/config", "/backups"):
            status, body = self.get(self.server, path, token=self.token)
            self.assertEqual(status, 200, f"{path} -> {status}")
            self.assertIn("<h1>", body)

    def test_the_json_endpoints_answer(self):
        for path in ("/api/inspect.json", "/api/overview.json",
                     "/api/config.json", "/api/backups.json"):
            status, body = self.get(self.server, path, token=self.token)
            self.assertEqual(status, 200, f"{path} -> {status}")
            self.assertIsInstance(json.loads(body), dict)

    def test_criterion_5_a_traversal_path_is_404(self):
        for path in ("/../../../etc/passwd", "/../config/agent.json",
                     "/%2e%2e/%2e%2e/etc/passwd", "/config/agent.json",
                     "/data/health.json", "/auth/github.env"):
            status, body = self.get(self.server, path, token=self.token)
            self.assertEqual(status, 404, f"{path} -> {status}")
            self.assertNotIn(SECRET, body)
            self.assertNotIn("root:", body)

    def test_criterion_5_the_404_names_the_routes_instead_of_a_directory(self):
        status, body = self.get(self.server, "/nope", token=self.token)
        self.assertEqual(status, 404)
        self.assertIn("/api/overview.json", body)

    def test_a_verify_name_must_be_a_listed_package(self):
        status, body = self.get(self.server, "/api/backups/..%2f..%2fconfig/verify.json",
                                token=self.token)
        self.assertEqual(status, 404, body)
        status, body = self.get(self.server, "/api/backups/nope/verify.json",
                                token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["code"], "package_unknown")

    def test_every_writing_verb_is_405(self):
        """Each writing verb, twenty times with a body — 80 requests, all 405.

        The repetition is the point (supervisor 7251463931): the first version
        sent one request per verb, and a 1–5 % chance of
        ``ConnectionAbortedError`` is invisible at that sample size. Measured
        before the fix: 4 aborts in 160 requests; after: 0 in 160.
        """
        for verb in ("POST", "PUT", "DELETE", "PATCH"):
            for attempt in range(20):
                request = urllib.request.Request(
                    f"http://127.0.0.1:{self.server.server_address[1]}/?t={self.token}",
                    data=b"{}", method=verb)
                try:
                    urllib.request.urlopen(request, timeout=10)
                    self.fail(f"{verb} 不该成功（第 {attempt + 1} 次）")
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 405, f"{verb} 第 {attempt + 1} 次")

    def test_a_refused_verb_answers_even_with_a_large_body(self):
        """The drain is capped, and a lying Content-Length still gets the 405."""
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}/?t={self.token}",
            data=b"x" * 4096, method="POST")
        try:
            urllib.request.urlopen(request, timeout=10)
            self.fail("POST 不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)

    def test_a_stalled_body_still_gets_a_405_within_the_deadline(self):
        """A client that declares 1 MiB and sends nothing must not hang the 405.

        The drain reads a *declared* length, so without a deadline a slow client
        pins the thread and never receives an answer (measured before the fix:
        no response at all in 6 s). The deadline is 5 s, so the bound asserted
        here is the constant plus a generous margin -- the point is that an
        answer *arrives*, not how fast.
        """
        import socket
        import time

        connection = socket.create_connection(
            ("127.0.0.1", self.server.server_address[1]), timeout=20)
        self.addCleanup(connection.close)
        connection.sendall(
            b"POST /?t=" + self.token.encode() + b" HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\nContent-Length: 1048576\r\n\r\n{}")
        connection.settimeout(workbench_ui_serve.DRAIN_TIMEOUT + 10)
        started = time.monotonic()
        status_line = connection.recv(200).split(b"\r\n")[0]
        elapsed = time.monotonic() - started
        self.assertIn(b"405", status_line, status_line)
        self.assertLess(elapsed, workbench_ui_serve.DRAIN_TIMEOUT + 5,
                        f"405 用了 {elapsed:.2f}s，超出 drain 时限的合理余量")


class TestNoWrites(_Workbench):
    """判据 3: the whole tree is byte-identical after every page was fetched."""

    def test_criterion_3_get_on_every_page_writes_nothing(self):
        self.health()
        (self.root / "backups" / f"{workbench_ui_lists.PKG_PREFIX}20261129").mkdir()
        (self.root / "archive" / "index.json").write_text(
            json.dumps({"schema_version": 1, "batches": []}), encoding="utf-8")
        server, token = self.serve()
        before = self.tree()
        for path in ("/", "/config", "/backups", "/api/inspect.json",
                     "/api/overview.json", "/api/config.json", "/api/backups.json"):
            status, _body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
        after = self.tree()
        self.assertEqual(before, after,
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(after) ^ set(before))))

    def test_the_page_does_not_touch_the_last_good_allowlist_copy(self):
        """``allowlist.load()`` would write ``.last-good``; the page must not."""
        server, token = self.serve()
        last_good = self.root / "allowlist.json.last-good"
        self.assertFalse(last_good.exists())
        self.get(server, "/", token=token)
        self.get(server, "/api/config.json", token=token)
        self.assertFalse(last_good.exists(),
                         "GET 触发了 allowlist 的 last-good 写入")


class TestNoTokenLeak(_Workbench):
    """判据 4: the real token appears in no response, page or JSON."""

    def test_criterion_4_the_token_is_in_no_response(self):
        self.health()
        server, token = self.serve()
        status, page = self.get(server, "/", token=token)
        self.assertEqual(status, 200)
        self.assertNotIn(SECRET, page, "总览页泄露了 token")
        for path in ("/config", "/backups", "/api/inspect.json",
                     "/api/overview.json", "/api/config.json", "/api/backups.json"):
            status, body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
            self.assertNotIn(SECRET, body, f"{path} 泄露了 token")

    def test_the_credential_line_names_the_source_only(self):
        self.health()
        view = workbench_ui_view.overview(self.inspection())
        self.assertIn("auth", view["credential"]["file"])
        self.assertNotIn(SECRET, json.dumps(view, default=str))
        self.assertNotIn(str(self.root), json.dumps(view["credential"], default=str),
                         "凭据路径必须是相对工作台根的")

    def test_the_inspect_endpoint_reports_no_absolute_config_or_token_path(self):
        """One deployment, one description: the JSON carries the same shape the
        page does. The root stays absolute — it *is* the deployment's identity."""
        server, token = self.serve()
        status, body = self.get(server, "/api/inspect.json", token=token)
        self.assertEqual(status, 200)
        evidence = json.loads(body)["evidence"]
        self.assertNotIn(str(self.root), evidence["config_path"])
        self.assertNotIn(str(self.root), evidence["token"]["file"])
        self.assertTrue(evidence["root"])
        self.assertNotIn(SECRET, body)


class TestEngineVerdict(_Workbench):
    """§8's three layers: ``phase: running`` alone is a dead engine's last word."""

    def verdict(self) -> str:
        return workbench_ui_view.overview(self.inspection())["engine"]["verdict"]

    def test_a_live_pid_with_a_fresh_heartbeat_is_healthy(self):
        self.health()
        self.assertEqual(self.verdict(), "healthy")

    def test_a_dead_pid_is_dead_even_when_the_snapshot_says_running(self):
        self.health(pid=999999, phase="running", running=True)
        self.assertEqual(self.verdict(), "dead")

    def test_a_stale_heartbeat_is_stalled_not_healthy(self):
        self.health(last_loop_at="2020-01-01T00:00:00Z")
        self.assertEqual(self.verdict(), "stalled")

    def test_degraded_is_reported_as_degraded(self):
        self.health(degraded=True, last_error="github 403")
        view = workbench_ui_view.overview(self.inspection())["engine"]
        self.assertEqual(view["verdict"], "degraded")
        self.assertEqual(view["last_error"], "github 403")

    def test_no_snapshot_is_dead(self):
        self.assertEqual(self.verdict(), "dead")


class TestPages(_Workbench):
    """The markup rules the questionnaire page is already held to."""

    def render_all(self) -> dict:
        insp = self.inspection()
        return {
            "home": workbench_ui_page.render_overview(
                workbench_ui_view.overview(insp)),
            "config": workbench_ui_page.render_config(
                workbench_ui_view.config_table(insp)),
            "backups": workbench_ui_page.render_backups(
                workbench_ui_view.backups(insp)),
            "token": workbench_ui_page.render_token_form("需要令牌"),
            "404": workbench_ui_page.render_not_found(list(workbench_ui_serve.ROUTES)),
        }

    def test_every_page_is_a_document_with_one_h1(self):
        for name, page in self.render_all().items():
            self.assertIn('<html lang="zh-CN">', page, name)
            head = page.split("</head>", 1)[0]
            self.assertIn('<meta charset="utf-8">', head, name)
            self.assertEqual(page.count("<h1>"), 1, name)

    def test_no_external_asset_is_referenced(self):
        for name, page in self.render_all().items():
            self.assertNotIn("<script", page, name)
            self.assertNotIn("http://", page.replace("http://127.0.0.1", ""), name)
            self.assertNotIn("https://", page, name)

    def test_every_table_has_a_caption(self):
        """A ``<table>`` without a caption has no accessible name at all.

        Measured on the first delivery: three tables per page and every one of
        them announced as "table" with nothing to tell them apart.
        """
        for name, page in self.render_all().items():
            self.assertEqual(page.count("<table>"), page.count("<caption>"),
                             f"{name}：每个 table 都要有 caption")

    def test_every_page_offers_a_skip_link_to_main(self):
        """``<main>`` is reachable by keyboard without tabbing the whole nav."""
        for name, page in self.render_all().items():
            self.assertIn('class="skip-link"', page, name)
            self.assertIn('href="#content"', page, name)
            self.assertIn('id="content"', page, name)
            self.assertLess(page.index('href="#content"'), page.index("<nav"),
                            f"{name}：skip link 必须在 nav 之前")

    def test_the_token_input_is_described_by_its_hint(self):
        page = workbench_ui_page.render_token_form("")
        self.assertIn('aria-describedby="t-hint"', page)
        self.assertIn('id="t-hint"', page)
        self.assertIn('<label for="t">', page)

    def test_the_backups_page_reports_a_relative_directory(self):
        """P2-1: every path below the root is relative, like the config page."""
        listing = workbench_ui_view.backups(self.inspection())
        self.assertEqual(listing["backups_dir"], workbench_ui_lists.BACKUPS_DIR)
        self.assertNotIn(str(self.root), listing["backups_dir"])

    def test_a_hostile_project_name_is_escaped(self):
        (self.root / "allowlist.json").write_text(json.dumps({
            "schema_version": 1,
            "defaults": {"mode": "observe", "creation_mode": "pm_created"},
            "projects": {"x": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                               "creation_mode": "pm_created", "issues": [],
                               "actions": [], "roles": [], "at_mode": False}},
        }), encoding="utf-8")
        page = workbench_ui_page.render_config(
            workbench_ui_view.config_table(self.inspection()))
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;", workbench_ui_page.page("t", "<b>&lt;x&gt;</b>"))

    def test_the_project_table_does_not_invent_an_enabled_column(self):
        page = workbench_ui_page.render_config(
            workbench_ui_view.config_table(self.inspection()))
        self.assertIn("M5", page, "enabled 一栏要写明由 M5 决定，而不是编一个值")

    def test_the_token_form_uses_get_only(self):
        page = workbench_ui_page.render_token_form("")
        self.assertIn('method="get"', page)
        self.assertNotIn('method="post"', page)


class TestConfigView(_Workbench):
    """The configuration half: redaction, projects, the model table."""

    def test_declared_paths_are_relative_to_the_root(self):
        table = workbench_ui_view.config_table(self.inspection())
        values = dict(table["fields"])
        self.assertEqual(values["state_dir"], "data")
        self.assertNotIn(str(self.root), values["state_dir"])
        self.assertNotIn(str(self.root), values["token 文件"])

    def test_projects_come_from_the_allowlist(self):
        table = workbench_ui_view.config_table(self.inspection())
        self.assertTrue(table["projects"]["ok"])
        row = table["projects"]["rows"][0]
        self.assertEqual(row["repo"], "owner/demo")
        self.assertEqual(row["issues"], 2)

    def test_a_broken_allowlist_is_a_field_not_a_crash(self):
        (self.root / "allowlist.json").write_text("{not json", encoding="utf-8")
        view = workbench_ui_view.config_table(self.inspection())
        self.assertFalse(view["projects"]["ok"])
        self.assertIn("读不出", view["projects"]["problem"])

    def test_a_broken_private_document_is_a_field_not_a_crash(self):
        (self.root / "config" / "agent.json").write_text("{oops", encoding="utf-8")
        insp = self.inspection()
        self.assertFalse(insp["ok"], "坏配置应由 inspect 报 ok=False")
        page = workbench_ui_page.render_config(
            workbench_ui_view.config_table(insp))
        self.assertIn("未能读取", page)

    def test_the_builtin_rotation_is_shown_when_none_is_declared(self):
        table = workbench_ui_view.config_table(self.inspection())
        self.assertEqual(table["models"]["declared"], "")
        self.assertTrue(table["models"]["builtin"])


class TestLists(_Workbench):
    """The backup and archive halves read manifests, and verify only on request."""

    def package(self, name: str, *, files: int = 1) -> Path:
        pkg = self.root / "backups" / f"{workbench_ui_lists.PKG_PREFIX}{name}"
        payload = pkg / "files"
        payload.mkdir(parents=True)
        body = payload / "a.txt"
        # ``newline=""``: the manifest counts bytes, and a platform that turns
        # "\n" into "\r\n" would make the packaged file one byte longer than
        # declared — a fixture bug that reads as a verifier bug.
        body.write_text("hello\n", encoding="utf-8", newline="")
        import hashlib
        raw = body.read_bytes()
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        (pkg / "manifest.json").write_text(json.dumps({
            "format_version": 1, "operation_id": "op-1",
            "created_at": "2026-11-29T00:00:00Z",
            "workbench": {"schema_version": 1}, "mode": "full",
            "counts": {"files": files, "bytes": len(raw)},
            "directories": [], "contains_credentials": False,
            "files": [{"path": "a.txt", "bytes": len(raw), "sha256": digest}],
        }), encoding="utf-8")
        return pkg

    def test_the_listing_reads_manifests_without_hashing(self):
        self.package("20261129")
        rows = workbench_ui_lists.rows(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["files"], 1)
        self.assertTrue(rows[0]["manifest_ok"])
        self.assertEqual(rows[0]["mode"], "full")

    def test_a_package_without_manifest_is_listed_as_unreadable(self):
        (self.root / "backups" / f"{workbench_ui_lists.PKG_PREFIX}empty").mkdir()
        rows = workbench_ui_lists.rows(self.root)
        self.assertFalse(rows[0]["manifest_ok"])
        self.assertIn("manifest", rows[0]["problem"])

    def test_verify_runs_only_for_a_listed_package_and_reports_ok(self):
        self.package("20261129")
        out = workbench_ui_lists.verify_package(self.inspection(), "wb-backup-20261129")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["checked"], 1)

    def test_verify_refuses_a_name_it_did_not_list(self):
        self.package("20261129")
        out = workbench_ui_lists.verify_package(self.inspection(), "../backups")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_unknown")

    def test_a_tampered_package_fails_verification(self):
        pkg = self.package("20261129")
        (pkg / "files" / "a.txt").write_text("tampered\n", encoding="utf-8")
        out = workbench_ui_lists.verify_package(self.inspection(), "wb-backup-20261129")
        self.assertFalse(out["ok"])
        self.assertTrue(any("hash" in line for line in out["errors"]), out["errors"])

    def test_the_archive_index_is_read_as_references(self):
        (self.root / "archive" / "index.json").write_text(json.dumps({
            "schema_version": 1,
            "batches": [{"archive_id": "a1", "kind": "issues", "source": "s",
                         "target": "t", "files": 2, "bytes": 10, "sha256": "sha256:x",
                         "created_at": "2026-11-29T00:00:00Z",
                         "retention": {"policy": "evidence", "days": 30},
                         "manifest": "m.json", "body": "x" * 100}],
        }), encoding="utf-8")
        out = workbench_ui_lists.archive(self.root)
        self.assertTrue(out["ok"])
        self.assertEqual(out["batches"][0]["archive_id"], "a1")
        self.assertNotIn("body", out["batches"][0], "索引只存引用，不复制正文")

    def test_a_broken_index_is_reported_not_silently_emptied(self):
        (self.root / "archive" / "index.json").write_text("{oops", encoding="utf-8")
        out = workbench_ui_lists.archive(self.root)
        self.assertFalse(out["ok"])
        self.assertIn("读不出", out["problem"])


class TestDependencies(unittest.TestCase):
    """判据 6: no dependency may be added, and nothing may start the page."""

    #: The modules this milestone added; every one of them must stay stdlib-only.
    MODULES = ("workbench_ui.py", "workbench_ui_serve.py", "workbench_ui_view.py",
               "workbench_ui_config.py", "workbench_ui_lists.py",
               "workbench_ui_page.py", "workbench_ui_style.py")

    def test_criterion_6_the_dependency_list_is_unchanged(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        block = text.split("dependencies = [", 1)[1].split("]", 1)[0]
        named = [line.strip().split(",")[0] for line in block.splitlines()
                 if line.strip() and not line.strip().startswith("#")]
        self.assertEqual(len(named), 2, named)
        self.assertTrue(any("aiohttp" in item for item in named), named)
        self.assertTrue(any("tzdata" in item for item in named), named)

    #: Third-party names a page like this is tempted to reach for. The list is
    #: explicit rather than "anything not in the stdlib": the assertion must be
    #: readable, and a new dependency would also have to appear in
    #: ``pyproject.toml``, which the case above pins.
    TEMPTING: ClassVar[frozenset[str]] = frozenset({
        "aiohttp", "requests", "flask", "fastapi", "jinja2", "django",
        "starlette", "tornado", "bottle"})

    def test_the_new_modules_import_no_third_party_package(self):
        """The dependency rule, from the one implementation in ``page_support``.

        ``TEMPTING`` stays a literal list rather than "anything outside the
        stdlib": the assertion has to be readable, and a real new dependency
        would also have to appear in ``pyproject.toml``, which the case above
        pins.
        """
        for path in page_modules(ROOT):
            hits = third_party_imports(path, self.TEMPTING)
            self.assertEqual(hits, [], f"{path.name}: {hits}")

    def test_the_page_is_started_by_the_launcher_and_not_by_autostart(self):
        """#156 replaced the M3 裁决 (cid 7248269554) on 2026-11-29.

        The old criterion was "no autostart entry, no launcher component": the
        page started by hand or not at all. The user's ruling is「工作台页面服务，
        默认常驻，可以选择关闭」, so ``launcher.py`` must carry the leg. What
        survives from the old rule is the other half — autostart stays out of it,
        because a scheduled task is a second owner of the same port, and the
        launcher is the one place this deployment starts things.
        """
        launcher = (ROOT / "super_agent" / "launcher.py").read_text(encoding="utf-8")
        self.assertIn("register_workbench_ui", launcher,
                      "launcher 必须注册工作台页面腿（#156 判据 9：默认常驻）")
        autostart = (ROOT / "super_agent" / "autostart.py").read_text(encoding="utf-8")
        self.assertNotIn("workbench_ui", autostart,
                         "autostart 不该启动这个页面：端口只许一个主人")


if __name__ == "__main__":
    unittest.main()
