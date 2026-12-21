"""P4-4: ``comments`` and ``list`` must read past page 1, and say so.

Three silent defects are pinned here, each as a counter-example:

* ``comments --last 2`` on a 250-comment issue returned ids 1/2, because the
  endpoint is oldest-first and page 1 was sliced at its tail;
* ``--grep`` searched page 1 only, so a match on page 3 read as "not there";
* ``list --limit N`` sent ``per_page=N`` and printed the prefix as the
  listing, so a 205-issue repository looked like an N-issue one, and a dead
  page 2 produced a short list with exit code 0.

Nothing here reaches GitHub: the page-level seam
(``issue_cli_query._page_call``) is replaced by a fake that speaks ``Link``
exactly as the API does.

Run: ``python -m pytest tests/test_github_comments_pagination.py -q``
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from super_agent import issue_cli, issue_cli_query
from super_agent.issue_transport import PageRead

ROOT = Path(__file__).resolve().parent.parent
PER_PAGE = 100


class FakePager:
    """One table of rows behind ``_page_call``, with real ``Link`` headers.

    ``fail_pages`` makes a page raise exactly like the transport does on an
    HTTP error (``SystemExit``), so the CLI's failure path is the production
    one. ``per_page`` is small where a test needs several pages cheaply.
    """

    def __init__(self, rows, *, per_page=PER_PAGE, fail_pages=(), link=True,
                 path_marker=""):
        self.rows = list(rows)
        self.per_page = per_page
        self.fail_pages = set(fail_pages)
        self.link = link
        self.path_marker = path_marker
        self.requests: list[dict] = []

    def page_count(self) -> int:
        return max(1, -(-len(self.rows) // self.per_page))

    def __call__(self, method, path, **_kw):
        if self.path_marker and self.path_marker not in path:
            raise AssertionError(f"unexpected path {path}")
        query = _query(path)
        page = int(query.get("page") or 1)
        per_page = int(query.get("per_page") or self.per_page)
        self.requests.append({"page": page, "per_page": per_page})
        if page in self.fail_pages:
            raise SystemExit(f"GitHub API 502 GET {path}：Bad Gateway")
        start = (page - 1) * per_page
        chunk = self.rows[start:start + per_page]
        return PageRead(chunk, self._headers(page, per_page))

    def _headers(self, page: int, per_page: int) -> dict:
        total = max(1, -(-len(self.rows) // per_page))
        if not self.link or page >= total:
            return {}
        base = f"https://api.github.com/x?per_page={per_page}"
        return {"Link": (f'<{base}&page={page + 1}>; rel="next", '
                         f'<{base}&page={total}>; rel="last"')}


def _query(path: str) -> dict:
    raw = path.split("?", 1)[1] if "?" in path else ""
    out: dict[str, str] = {}
    for part in raw.split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            out[key] = value
    return out


def comments(n: int) -> list[dict]:
    return [{"id": i, "created_at": "2026-12-02T00:00:00Z",
             "body": f"body {i}"} for i in range(1, n + 1)]


def issues(n: int) -> list[dict]:
    return [{"number": i, "title": f"t{i}", "labels": []}
            for i in range(1, n + 1)]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.projects = self.root / "projects.json"
        self.projects.write_text(
            json.dumps({"projects": {"demo": "placeholder/example"}}),
            encoding="utf-8")
        self._orig_call = issue_cli_query._call
        self._orig_page = issue_cli_query._page_call
        os.environ.pop("GITHUB_TOKEN", None)
        self.pager = None

    def tearDown(self):
        issue_cli_query._call = self._orig_call
        issue_cli_query._page_call = self._orig_page
        self.tmp.cleanup()

    def use(self, pager: FakePager):
        self.pager = pager
        issue_cli_query._page_call = pager
        # ``_call`` is the write path's exit; no test here should reach it.
        issue_cli_query._call = lambda *_a, **_k: self.fail("unexpected _call")

    def base(self):
        return ["--projects-file", str(self.projects),
                "--env-file", str(self.root / "absent.env")]

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = issue_cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def comments_cli(self, *extra):
        return self.run_cli("comments", "--project", "demo", "--issue", "1",
                            *extra, *self.base())

    def list_cli(self, *extra):
        return self.run_cli("list", "--project", "demo", *extra, *self.base())


class LastIsReallyLast(Case):
    """250 comments: ``--last 2`` must be 249/250, never 1/2."""

    def test_last_two_are_the_newest(self):
        pager = FakePager(comments(250), path_marker="/comments")
        self.use(pager)
        code, out, err = self.comments_cli("--last", "2")
        self.assertEqual(code, 0, err)
        self.assertIn(" 249 body 249", out)
        self.assertIn(" 250 body 250", out)
        self.assertNotIn(" 1 body 1", out)
        self.assertIn("(2 comments", out)
        self.assertEqual(sorted({r["page"] for r in pager.requests}), [1, 3],
                         "page 1 locates rel=last; the rows come from page 3")

    def test_the_newest_page_is_read_first(self):
        """Locating the end is one request; the rows come from the last page."""
        pager = FakePager(comments(250), path_marker="/comments")
        self.use(pager)
        self.comments_cli("--last", "5")
        self.assertEqual(pager.requests[0]["page"], 1,
                         "page 1 is the only way to learn rel=last")
        self.assertIn(3, [r["page"] for r in pager.requests],
                      "the last page must be read, not page 1 alone")

    def test_last_larger_than_the_last_page_walks_back(self):
        self.use(FakePager(comments(250), path_marker="/comments"))
        code, out, _err = self.comments_cli("--last", "150")
        self.assertEqual(code, 0)
        self.assertIn(" 250 body 250", out)
        self.assertIn(" 101 body 101", out)
        self.assertNotIn(" 100 body 100", out)
        self.assertIn("(150 comments", out)

    def test_no_last_prints_the_whole_history(self):
        self.use(FakePager(comments(250), path_marker="/comments"))
        code, out, _err = self.comments_cli()
        self.assertEqual(code, 0)
        self.assertIn(" 1 body 1", out)
        self.assertIn(" 250 body 250", out)
        self.assertIn("(250 comments", out)


class GrepReadsHistory(Case):
    """A match on the last page is still a match."""

    def test_a_match_only_on_the_last_page_is_found(self):
        rows = comments(250)
        rows[-1]["body"] = "needle on the last page"
        self.use(FakePager(rows, path_marker="/comments"))
        code, out, _err = self.comments_cli("--grep", "needle")
        self.assertEqual(code, 0)
        self.assertIn(" 250 needle on the last page", out)
        self.assertIn("(1 comments", out)

    def test_a_real_miss_still_says_it_scanned_everything(self):
        self.use(FakePager(comments(250), path_marker="/comments"))
        code, out, _err = self.comments_cli("--grep", "absent")
        self.assertEqual(code, 0)
        self.assertIn("没命中", out)
        self.assertIn("本单共 250 条评论", out)

    def test_first_page_only_is_opt_in_and_says_so(self):
        rows = comments(250)
        rows[-1]["body"] = "needle on the last page"
        self.use(FakePager(rows, path_marker="/comments"))
        code, out, _err = self.comments_cli("--grep", "needle",
                                            "--first-page-only")
        self.assertNotEqual(code, 0, "a partial answer is not a clean exit")
        self.assertIn("没命中", out)
        self.assertIn("--first-page-only", out)
        self.assertIn("不是最新", out)


class ADeadPageIsNotTheEnd(Case):
    """Page 2 dies: the answer is an error, not page 1."""

    def test_comments_last_page_failure_warns_and_exits_nonzero(self):
        pager = FakePager(comments(250), fail_pages={3},
                          path_marker="/comments")
        self.use(pager)
        code, out, _err = self.comments_cli("--last", "5")
        self.assertNotEqual(code, 0, "a dead page must not exit 0")
        self.assertIn("警告", out)
        self.assertIn("没有读完", out)
        self.assertNotIn("(5 comments", out,
                         "no result line: nothing was answered")
        self.assertIn(3, [r["page"] for r in pager.requests])

    def test_a_dead_page_outside_the_window_is_not_read(self):
        """``--last 5`` needs the last page only; page 2 is never requested."""
        pager = FakePager(comments(250), fail_pages={2},
                          path_marker="/comments")
        self.use(pager)
        code, out, err = self.comments_cli("--last", "5")
        self.assertEqual(code, 0, err)
        self.assertNotIn(2, [r["page"] for r in pager.requests])
        self.assertIn("(5 comments", out)

    def test_grep_does_not_pretend_a_failed_history_is_a_miss(self):
        self.use(FakePager(comments(250), fail_pages={2},
                           path_marker="/comments"))
        code, out, _err = self.comments_cli("--grep", "needle")
        self.assertNotEqual(code, 0)
        self.assertIn("没有读完", out)
        self.assertNotIn("没有一条含该串", out,
                         "an unread history is not a proven miss")

    def test_list_second_page_failure_warns_and_exits_nonzero(self):
        self.use(FakePager(issues(205), fail_pages={2}))
        code, out, _err = self.list_cli("--limit", "5")
        self.assertNotEqual(code, 0)
        self.assertIn("警告", out)
        self.assertIn("没有读完", out)
        self.assertNotIn("(共 205 张单", out)


class LimitCapsOutputNotRequest(Case):
    """``--limit 5`` on 205 issues reads the listing and prints five lines."""

    def test_all_pages_are_requested(self):
        pager = FakePager(issues(205))
        self.use(pager)
        code, _out, _err = self.list_cli("--limit", "5")
        self.assertEqual(code, 0)
        self.assertEqual([r["page"] for r in pager.requests], [1, 2, 3],
                         "the whole listing is read before the cap applies")
        self.assertTrue(all(r["per_page"] == PER_PAGE for r in pager.requests),
                        "the request is not capped by --limit")

    def test_only_limit_lines_are_printed_and_the_total_is_named(self):
        self.use(FakePager(issues(205)))
        code, out, _err = self.list_cli("--limit", "5")
        self.assertEqual(code, 0)
        lines = [x for x in out.splitlines() if x.startswith("#")]
        self.assertEqual(len(lines), 5)
        self.assertIn("#   1", lines[0])
        self.assertIn("#   5", lines[-1])
        self.assertIn("共 205 张单", out)
        self.assertIn("--limit 5", out)

    def test_a_limit_past_the_listing_prints_all_without_a_cap_notice(self):
        self.use(FakePager(issues(205)))
        code, out, _err = self.list_cli("--limit", "500")
        self.assertEqual(code, 0)
        lines = [x for x in out.splitlines() if x.startswith("#")]
        self.assertEqual(len(lines), 205)
        self.assertNotIn("--limit", out)

    def test_pull_requests_are_skipped_after_the_walk(self):
        rows = issues(205)
        rows[0]["pull_request"] = {"url": "x"}
        self.use(FakePager(rows))
        code, out, _err = self.list_cli("--limit", "500")
        self.assertEqual(code, 0)
        lines = [x for x in out.splitlines() if x.startswith("#")]
        self.assertEqual(len(lines), 204)
        self.assertNotIn("#   1", lines[0])


class ThePageReadSeamIsProductionShaped(Case):
    """``call_page`` keeps the headers ``call`` drops, same auth and errors."""

    def setUp(self):
        previous = os.environ.get("GITHUB_TOKEN")
        if previous is None:
            self.addCleanup(os.environ.pop, "GITHUB_TOKEN", None)
        else:
            self.addCleanup(os.environ.__setitem__, "GITHUB_TOKEN", previous)
        super().setUp()
        os.environ["GITHUB_TOKEN"] = "stub-token"

    def test_call_page_returns_body_and_link_headers(self):
        from super_agent import issue_transport
        from super_agent.github import client

        seen = {}

        class FakeResp:
            def __init__(self):
                self.body = [{"id": 1}]
                self.headers = {"Link": '<https://x?page=2>; rel="next"'}

        def fake_get(url, *, headers=None, timeout_s=0.0):
            seen["url"] = url
            seen["headers"] = dict(headers or {})
            return FakeResp()

        orig = client.get
        client.get = fake_get
        try:
            got = issue_transport.call_page(
                "GET", "/repos/o/r/issues?per_page=100&page=1",
                table=_stub_roles())
        finally:
            client.get = orig
        self.assertEqual(got.body, [{"id": 1}])
        self.assertIn("rel=\"next\"", got.headers["Link"])
        self.assertTrue(seen["url"].startswith("https://api.github.com/"))
        self.assertIn("Authorization", seen["headers"],
                      "same auth as every other transport call")

    def test_a_transport_failure_keeps_the_historical_exit_text(self):
        from super_agent import issue_transport
        from super_agent.github import client

        def fake_get(url, **_kw):
            raise client.HttpError("502 bad gateway", status=502, url=url)

        orig = client.get
        client.get = fake_get
        try:
            with self.assertRaises(SystemExit) as caught:
                issue_transport.call_page("GET", "/repos/o/r/issues",
                                          table=_stub_roles())
        finally:
            client.get = orig
        self.assertIn("GitHub API 502", str(caught.exception))

    def test_call_page_is_get_only(self):
        from super_agent import issue_transport
        with self.assertRaises(ValueError):
            issue_transport.call_page("POST", "/repos/o/r/issues",
                                      table=_stub_roles())


def _stub_roles():
    from types import SimpleNamespace
    return SimpleNamespace(user_agent="test-agent")


if __name__ == "__main__":
    unittest.main()
