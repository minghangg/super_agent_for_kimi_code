"""#181: the questionnaire inside the workbench — badge, page, answer, redirect.

Every case runs through the **production entry points**: a real socket, the real
route table, the real gate, and the store the engine writes. The failures this
ticket is judged on are the ones a renderer unit test cannot see:

1. **the badge counts what is pending, and zero is a real zero** — the overview's
   project table and the project page read the same tally, and a deployment with
   no question directory says so instead of showing a red box;
2. **stale is refused, not answered** — a question whose record no longer matches
   the current requirement revision answers 410 and writes nothing;
3. **an answer reaches the AT** — the submit path calls the injected transport
   with the resolved session, after the answer document is on disk; a deployment
   with no transport keeps the document and answers 409 rather than "submitted";
4. **the old link still works** — ``/q/<qid>`` on 58731 redirects to the
   workbench page when the workbench published an address, and stays local when
   it has not.

Run: ``python -m pytest tests/test_iss181_questions.py -n 8 -q``
"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import (
    agent_config,
    at_links,
    at_serve,
    at_store,
    workbench_root,
    workbench_ui_questions,
    workbench_ui_serve,
    workbench_ui_view,
)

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
        "alpha": {"repo": "owner/alpha", "cwd": ".", "mode": "assist",
                  "creation_mode": "pm_created", "issues": [1],
                  "actions": ["collect"], "roles": ["worker", "qa"]},
        "beta": {"repo": "owner/beta", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [],
                 "actions": ["collect"], "roles": ["worker"]},
    },
}

PACKAGE = {
    "requirement_id": "owner/alpha#1", "revision": 2,
    "requirement_hash": "sha256:" + "a" * 64, "status": "clarifying",
    "source_ref": "cid:9100", "source_comment_id": 9100,
    "objective": "先做 A 还是 B",
    "open_questions": ["先做 A 还是 B？"],
    "interaction": {"options": [{"id": "a", "label": "先做 A"},
                                {"id": "b", "label": "先做 B"}],
                    "choice_mode": "single", "allow_custom": True},
}

PROJECTION = {"schema_version": 1,
              "requirements": {"owner/alpha#1": {"current": PACKAGE}},
              "seen_comment_ids": [], "errors": []}


class _Workbench(unittest.TestCase):
    """A scratch workbench, one question on disk, and a bound server."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        for name in ("config", "data", "state", "handoff", "archive", "backups",
                     "trash", "auth"):
            (self.root / name).mkdir(parents=True)
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        (self.root / "requirements.json").write_text(
            json.dumps(PROJECTION), encoding="utf-8")
        self._saved = {key: os.environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()
        self.sent = []
        self.qid = at_store.create_question(
            root=self.root, thread="owner/alpha#1", issue=1, comment_id=9100,
            sid="at-alpha-1", question="先做 A 还是 B？",
            requirement=PACKAGE, binding_keys=["owner/alpha#1"])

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

    def serve(self, *, token: str = "tok-181-abcdefghij", transport=None):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=self.inspection, transport=transport)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, *, token: str | None = None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def post(self, server, path: str, fields: dict, *, token: str | None = None,
             headers: dict | None = None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        body = urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def csrf_from(self, page: str) -> str:
        marker = 'name="csrf" value="'
        start = page.index(marker) + len(marker)
        return page[start:page.index('"', start)]


class TestTheStoreIsShared(unittest.TestCase):
    """Run from the second test class: the store functions moved, they did not change."""

    def test_at_serve_still_publishes_the_names_its_callers_use(self):
        """``at_serve.url`` was read by the engine and by ``at_cli`` before #181."""
        self.assertTrue(callable(at_serve.url))
        self.assertEqual(at_serve.url(59999, "abc"),
                         "http://127.0.0.1:59999/q/abc")
        self.assertTrue(callable(at_serve.load))

    def test_a_question_is_a_file_a_link_a_name(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            qid = at_store.create_question(
                root=root, thread="owner/demo#1", issue=1, comment_id=7,
                sid="at-demo-1", question="Q?")
            self.assertTrue((root / "atserve" / "questions" / f"{qid}.json").is_file())
            self.assertEqual(at_store.load(root, qid)["question"], "Q?")

    def test_ensure_question_is_once_per_comment_and_hash(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = {"root": root, "thread": "owner/demo#1", "issue": 1,
                      "comment_id": 7, "sid": "at-demo-1", "question": "Q?",
                      "requirement": PACKAGE}
            self.assertEqual(at_store.ensure_question(**kwargs),
                             at_store.ensure_question(**kwargs))


class TestTheLinkPointsOneWay(unittest.TestCase):
    """``at_links``: one decision about which surface a question answers on."""

    def test_no_published_address_means_the_legacy_link(self):
        with TemporaryDirectory() as tmp:
            link = at_links.link(root=tmp, cfg={}, qid="abc", port=59999)
        self.assertEqual(link, "http://127.0.0.1:59999/q/abc")

    def test_a_published_address_points_at_the_workbench_page(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / at_links.URL_FILE).write_text(
                "http://127.0.0.1:58733/?t=secret\n", encoding="utf-8")
            link = at_links.link(root=tmp, cfg={}, qid="abc", port=59999)
        self.assertEqual(link, "http://127.0.0.1:58733/questions/abc")
        self.assertNotIn("secret", link)

    def test_the_legacy_mode_is_configured_not_probed(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / at_links.URL_FILE).write_text(
                "http://127.0.0.1:58733/?t=x\n", encoding="utf-8")
            link = at_links.link(root=tmp, cfg={"engine": {
                at_links.MODE_KEY: at_links.LEGACY}}, qid="abc", port=59999)
        self.assertEqual(link, "http://127.0.0.1:59999/q/abc")


class TestTheBadge(_Workbench):
    """1: the pending count, per project, and a zero that is a real zero."""

    def test_the_overview_row_carries_the_pending_count(self):
        from super_agent import workbench_ui_overview

        view = workbench_ui_overview.overview(self.inspection())
        rows = {row["name"]: row for row in view["projects"]}
        self.assertEqual(rows["alpha"]["questions_pending"], 1)
        self.assertEqual(rows["beta"]["questions_pending"], 0)
        self.assertEqual(view["questions"]["pending"], 1)

    def test_an_answered_question_leaves_the_badge(self):
        at_store.save(self.root, dict(
            at_store.load(self.root, self.qid), submitted=True,
            status="submitted"))
        self.assertEqual(
            workbench_ui_questions.counts(self.root,
                                          {"ok": True, "rows": [
                                              {"name": "alpha",
                                               "repo": "owner/alpha"}]})["by_repo"],
            {"owner/alpha": 0})

    def test_a_question_whose_repo_is_unlisted_is_not_guessed_into_a_project(self):
        at_store.create_question(root=self.root, thread="owner/gamma#9", issue=9,
                                 comment_id=9, sid="at-gamma-1", question="Q?")
        found = workbench_ui_questions.counts(
            self.root, {"ok": True, "rows": [{"name": "alpha",
                                              "repo": "owner/alpha"}]})
        self.assertEqual(found["unattributed"], 1)
        self.assertEqual(found["by_repo"], {"owner/alpha": 1})

    def test_no_question_directory_is_a_zero_with_a_reason(self):
        """No directory at all is "never asked", not "could not read"."""
        empty = Path(self._tmp.name) / "never-asked"
        empty.mkdir()
        found = workbench_ui_questions.rows(empty)
        self.assertFalse(found["exists"])
        self.assertEqual(found["rows"], [])

    def test_the_project_page_lists_this_projects_questions(self):
        from super_agent import workbench_ui_project_extra

        view = workbench_ui_project_extra.page_view(self.inspection(), "alpha")
        self.assertEqual(view["questions"]["pending"], 1)
        self.assertEqual(len(view["questions"]["rows"]), 1)


class TestThePages(_Workbench):
    """2: the list, the question, and the status of each."""

    def test_the_list_answers_with_the_question(self):
        server, token = self.serve()
        status, body = self.get(server, "/questions", token=token)
        self.assertEqual(status, 200)
        self.assertIn("先做 A 还是 B", body)
        self.assertIn(self.qid, body)

    def test_one_question_answers_a_form_carrying_csrf(self):
        server, token = self.serve()
        status, body = self.get(server, f"/questions/{self.qid}", token=token)
        self.assertEqual(status, 200)
        self.assertIn("<form", body)
        self.assertIn('name="csrf"', body)
        self.assertIn("先做 A", body)

    def test_an_unknown_question_is_404_not_an_empty_form(self):
        server, token = self.serve()
        status, body = self.get(server, "/questions/nope", token=token)
        self.assertEqual(status, 404)
        self.assertNotIn("<form", body)

    def test_a_stale_question_is_410_and_offers_no_form(self):
        newer = dict(PACKAGE, revision=3,
                     requirement_hash="sha256:" + "b" * 64)
        (self.root / "requirements.json").write_text(json.dumps(
            {"schema_version": 1,
             "requirements": {"owner/alpha#1": {"current": newer}},
             "seen_comment_ids": [], "errors": []}), encoding="utf-8")
        server, token = self.serve()
        status, body = self.get(server, f"/questions/{self.qid}", token=token)
        self.assertEqual(status, 410)
        self.assertNotIn("<form", body)
        self.assertIn("已过期", body)

    def test_every_page_holds_the_markup_invariants(self):
        server, token = self.serve()
        pages = {}
        for path in ("/questions", f"/questions/{self.qid}"):
            status, body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
            pages[path] = body
        from page_support import assert_page_invariants

        assert_page_invariants(self, pages, check_http=True)


class TestTheAnswer(_Workbench):
    """3: an answer is saved, then sent; stale and duplicate are refused."""

    def test_an_answer_reaches_the_at_session(self):
        sent = []
        server, token = self.serve(
            transport=lambda sid, text: sent.append((sid, text)))
        _status, page = self.get(server, f"/questions/{self.qid}", token=token)
        status, body = self.post(server, f"/questions/{self.qid}",
                                 {"choice": "a", "answer": "先做 A",
                                  "csrf": self.csrf_from(page)}, token=token)
        self.assertEqual(status, 200, body)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "at-alpha-1")
        self.assertIn("#1", sent[0][1])
        record = at_store.load(self.root, self.qid)
        self.assertTrue(record["submitted"])
        self.assertTrue(Path(record["answer_file"]).is_file())

    def test_no_transport_says_it_did_not_send(self):
        server, token = self.serve(transport=None)
        _status, page = self.get(server, f"/questions/{self.qid}", token=token)
        status, body = self.post(server, f"/questions/{self.qid}",
                                 {"choice": "a",
                                  "csrf": self.csrf_from(page)}, token=token)
        self.assertEqual(status, 409, body)
        self.assertIn("没有回传", body)
        self.assertFalse(at_store.load(self.root, self.qid)["submitted"])

    def test_a_missing_csrf_value_is_refused_and_writes_nothing(self):
        sent = []
        server, token = self.serve(
            transport=lambda sid, text: sent.append(sid))
        status, _body = self.post(server, f"/questions/{self.qid}",
                                  {"choice": "a"}, token=token)
        self.assertEqual(status, 403)
        self.assertEqual(sent, [])
        self.assertFalse(at_store.load(self.root, self.qid)["submitted"])

    def test_a_second_submit_does_not_send_again(self):
        sent = []
        server, token = self.serve(
            transport=lambda sid, text: sent.append(sid))
        _status, page = self.get(server, f"/questions/{self.qid}", token=token)
        fields = {"choice": "a", "csrf": self.csrf_from(page)}
        self.assertEqual(self.post(server, f"/questions/{self.qid}", fields,
                                   token=token)[0], 200)
        status, _body = self.post(server, f"/questions/{self.qid}", fields,
                                  token=token)
        self.assertEqual(status, 409)
        self.assertEqual(len(sent), 1)


class TestTheOldLink(_Workbench):
    """4: ``/q/<qid>`` redirects to the workbench once it has an address."""

    def test_the_redirect_goes_to_the_question_page(self):
        server = at_serve.serve(root=self.root, port=0,
                                workbench_base="http://127.0.0.1:58733")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/q/{self.qid}")
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            opener.open(request, timeout=10)
            self.fail("expected a redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 301)
            location = exc.headers["Location"]
        self.assertEqual(location, f"http://127.0.0.1:58733/questions/{self.qid}")

    def test_without_a_workbench_address_the_page_still_answers(self):
        # This question is the newest revision, so the page is a form; the test
        # asserts the local page answered instead of redirecting.
        # ``serve`` alone wires no resolver, and a question that carries a
        # requirement id is then refused as unverifiable (fail closed, by design).
        # The deployment's own wiring is what ``run`` passes.
        requirement_resolver, binding_resolver = at_serve._deployment_resolvers(
            self.root)
        server = at_serve.serve(root=self.root, port=0, workbench_base="",
                                requirement_resolver=requirement_resolver,
                                binding_resolver=binding_resolver)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/q/{self.qid}", timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("先做 A", response.read().decode("utf-8"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A handler that reports a 3xx as an error instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


if __name__ == "__main__":
    unittest.main()
