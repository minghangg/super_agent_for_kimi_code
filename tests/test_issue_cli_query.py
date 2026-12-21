"""#186: the read path must show how much it dropped.

The audited failure was not a truncation bug -- ``show`` truncated on purpose --
it was that the cut was *invisible*: a bare ``…`` reads as "the sentence ended".
So these tests assert on what the caller can see:

* a shortened body names the total and the flag that removes the cut;
* a body that fits is printed whole, with no hint;
* ``--grep`` that misses does not look like an issue with no comments;
* ``comments`` states the printed body bytes.

Nothing here reaches GitHub: ``_call`` is replaced with a stub.

Run: ``python -m pytest tests/test_issue_cli_query.py -q``
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from super_agent import issue_cli, issue_cli_query
from super_agent.issue_transport import PageRead

ROOT = Path(__file__).resolve().parent.parent

#: Runs the real CLI in a real process with ``_call`` stubbed to one fixture.
#: Needed because ``redirect_stdout`` in-process cannot reproduce a shell
#: redirect: it swaps ``sys.stdout``, while a caller's ``> f.txt`` swaps the
#: file descriptor. Only a child process exercises the second case.
_DRIVER = '''
import json, os
from super_agent import issue_cli, issue_cli_query
from super_agent.issue_transport import PageRead
rows = json.load(open(os.environ["FIXTURE"], encoding="utf-8"))
issue_cli_query._call = lambda method, path, **kw: rows
issue_cli_query._page_call = lambda method, path, **kw: PageRead(rows, {})
raise SystemExit(issue_cli.main(os.environ["ARGV"].split("\\x1f")))
'''


class QueryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.projects = self.root / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": "placeholder/example"}}),
                                 encoding="utf-8")
        self._env = dict(os.environ)
        self._orig_call = issue_cli_query._call
        self._orig_page_call = issue_cli_query._page_call
        os.environ.pop("GITHUB_TOKEN", None)
        self.issue = {}
        self.comments = []

    def tearDown(self):
        issue_cli_query._call = self._orig_call
        issue_cli_query._page_call = self._orig_page_call
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def stub(self):
        def call(method, path, **_kw):
            if path.endswith("/comments?per_page=100"):
                return self.comments
            return self.issue

        def page_call(method, path, **_kw):
            # The P4-4 seam: one page of rows plus the headers ``Link`` rides
            # in. A single short page means the listing ended there.
            if "/comments" in path:
                return PageRead(self.comments, {})
            return PageRead(self.issue if isinstance(self.issue, list) else [],
                            {})

        issue_cli_query._call = call
        issue_cli_query._page_call = page_call

    def run_cli(self, *argv):
        self.stub()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = issue_cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def base(self):
        return ["--projects-file", str(self.projects),
                "--env-file", str(self.root / "absent.env")]

    def show(self, *extra):
        return self.run_cli("show", "--project", "demo", "--issue", "1", *extra, *self.base())

    def comments_cli(self, *extra):
        return self.run_cli("comments", "--project", "demo", "--issue", "1",
                            *extra, *self.base())


class ShowTruncation(QueryCase):
    def test_cut_names_total_and_flag(self):
        self.issue = {"number": 1, "state": "open", "title": "t", "body": "x" * 5000}
        code, out, _err = self.show("--chars", "100")
        self.assertEqual(code, 0)
        self.assertIn("x" * 100, out)
        self.assertNotIn("x" * 101, out)
        self.assertIn("截断：共 5000 字节", out)
        self.assertIn("--chars 5000", out)

    def test_default_covers_body_up_to_20000(self):
        self.issue = {"number": 1, "state": "open", "title": "t", "body": "y" * 5000}
        code, out, _err = self.show()
        self.assertEqual(code, 0)
        self.assertIn("y" * 5000, out)
        self.assertNotIn("截断", out)

    def test_body_past_default_still_reports(self):
        body = "z" * 20005
        self.issue = {"number": 1, "state": "open", "title": "t", "body": body}
        code, out, _err = self.show()
        self.assertEqual(code, 0)
        self.assertIn("截断：共 20005 字节", out)
        self.assertIn("--chars 20005", out)

    def test_byte_count_is_utf8_not_chars(self):
        # "≥" is 3 bytes; a character count would say 3 here and mislead anyone
        # comparing against ``wc -c``.
        self.issue = {"number": 1, "state": "open", "title": "t", "body": "≥" * 20000}
        code, out, _err = self.show("--chars", "10")
        self.assertEqual(code, 0)
        self.assertIn("截断：共 60000 字节", out)


class GrepMiss(QueryCase):
    def test_miss_says_it_missed(self):
        self.comments = [{"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "hello"}]
        code, out, err = self.comments_cli("--grep", "7211810697")
        self.assertEqual(code, 0)
        self.assertIn("(0 comments, 0 字节)", out)
        self.assertIn("没命中", out)
        self.assertIn("本单共 1 条评论", out)
        self.assertIn("hello", out)
        self.assertIn("去掉 --grep", out)
        self.assertEqual(err, "")

    def test_miss_survives_stdout_only_redirect(self):
        """QA P0: the reader redirects stdout and drops stderr.

        ``redirect_stdout`` swaps ``sys.stdout``; a shell ``> f.txt`` swaps the
        file descriptor. Only a child process shows what the file really holds,
        so this runs the audited command shape end to end.
        """
        self.comments = [{"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "hello"}]
        fixture = self.root / "rows.json"
        fixture.write_text(json.dumps(self.comments), encoding="utf-8")
        driver = self.root / "driver.py"
        driver.write_text(_DRIVER, encoding="utf-8")
        f = self.root / "f.txt"
        argv = ["comments", "--project", "demo", "--issue", "1",
                "--grep", "7211810697", *self.base()]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        env["FIXTURE"] = str(fixture)
        env["ARGV"] = "\x1f".join(argv)
        with f.open("wb") as sink:
            proc = subprocess.run([sys.executable, str(driver)], cwd=str(ROOT),
                                  env=env, check=False, stdout=sink,
                                  stderr=subprocess.DEVNULL, timeout=60)
        self.assertEqual(proc.returncode, 0)
        body = f.read_text(encoding="utf-8")
        self.assertIn("没命中", body)
        self.assertIn("本单共 1 条评论", body)
        self.assertIn("(0 comments, 0 字节)", body)

    def test_empty_issue_is_not_a_miss(self):
        self.comments = []
        code, out, err = self.comments_cli("--grep", "x")
        self.assertEqual(code, 0)
        self.assertIn("(0 comments, 0 字节)", out)
        self.assertIn("没有任何评论", out)
        self.assertEqual(err, "")

    def test_hit_is_silent(self):
        self.comments = [{"id": 7, "created_at": "2026-12-02T00:00:00Z", "body": "target here"}]
        code, out, err = self.comments_cli("--grep", "target")
        self.assertEqual(code, 0)
        self.assertIn("7", out)
        self.assertEqual(err, "")


class CommentsFooter(QueryCase):
    def test_footer_carries_body_bytes(self):
        self.comments = [
            {"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "abc"},
            {"id": 2, "created_at": "2026-12-02T00:00:00Z", "body": "de"},
        ]
        code, out, _err = self.comments_cli()
        self.assertEqual(code, 0)
        self.assertIn("(2 comments, 5 字节)", out)

    def test_last_window_counts_only_printed_rows(self):
        self.comments = [
            {"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "aaaa"},
            {"id": 2, "created_at": "2026-12-02T00:00:00Z", "body": "bb"},
        ]
        code, out, _err = self.comments_cli("--last", "1")
        self.assertEqual(code, 0)
        self.assertIn("(1 comments, 2 字节)", out)

    def test_full_body_cut_is_named(self):
        self.comments = [{"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "q" * 900}]
        code, out, _err = self.comments_cli("--full", "--chars", "100")
        self.assertEqual(code, 0)
        self.assertIn("q" * 100, out)
        self.assertNotIn("q" * 101, out)
        self.assertIn("本条截断：共 900 字节", out)

    def test_full_body_under_cap_is_silent(self):
        self.comments = [{"id": 1, "created_at": "2026-12-02T00:00:00Z", "body": "short"}]
        code, out, _err = self.comments_cli("--full")
        self.assertEqual(code, 0)
        self.assertIn("short", out)
        self.assertNotIn("截断", out)


if __name__ == "__main__":
    unittest.main()
