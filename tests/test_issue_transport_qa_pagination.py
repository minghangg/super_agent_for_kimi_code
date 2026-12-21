"""``has_qa_comment`` must read the whole comment history, and never lie on a fault.

The ``close`` gate asked page 1 only, so a QA conclusion written after the
100th comment read as "no QA" and the issue could not be closed. Three facts
are pinned here:

* a QA marker at comment 201 is found (the walk follows ``Link``);
* page 2 dying raises instead of returning False -- an unread history is not a
  proven absence, and False there becomes a policy refusal;
* a history with no ``[QA]`` anywhere answers False.

The seam replaced is ``issue_transport.call_page``: the same page-level one the
pagination tests use, so the fake speaks ``Link`` exactly as the API does.

Run: ``python -m pytest tests/test_issue_transport_qa_pagination.py -q``
"""
from __future__ import annotations

import unittest

from super_agent import issue_transport
from super_agent.issue_transport import PageRead

PER_PAGE = issue_transport.COMMENTS_PER_PAGE


class FakeComments:
    """One comment table behind ``call_page``, with real ``Link`` headers."""

    def __init__(self, rows, *, fail_pages=()):
        self.rows = list(rows)
        self.fail_pages = set(fail_pages)
        self.requests: list[int] = []

    def __call__(self, method, path, **_kw):
        assert method == "GET", method
        assert "/comments?" in path, path
        query = _query(path)
        page = int(query.get("page") or 1)
        per_page = int(query.get("per_page") or PER_PAGE)
        self.requests.append(page)
        if page in self.fail_pages:
            raise SystemExit(f"GitHub API 502 GET {path}：Bad Gateway")
        start = (page - 1) * per_page
        chunk = self.rows[start:start + per_page]
        return PageRead(chunk, self._headers(page, per_page))

    def _headers(self, page: int, per_page: int) -> dict:
        total = max(1, -(-len(self.rows) // per_page))
        if page >= total:
            return {}
        # The real API names the same endpoint it served; the fake must too, or
        # the URL-following branch would look like a different resource.
        base = (f"https://api.github.com/x/comments?per_page={per_page}")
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
    return [{"id": i, "body": f"body {i}"} for i in range(1, n + 1)]


class Case(unittest.TestCase):
    def setUp(self):
        self._orig = issue_transport.call_page
        self.pager = None

    def tearDown(self):
        issue_transport.call_page = self._orig

    def use(self, pager: FakeComments) -> FakeComments:
        self.pager = pager
        issue_transport.call_page = pager
        return pager

    def ask(self) -> bool:
        return issue_transport.has_qa_comment("placeholder/example", 1)


class QaPastPageOneIsFound(Case):
    def test_qa_on_comment_201_is_found(self):
        rows = comments(250)
        rows[200]["body"] = "[qa-k1]-[完工]-[notify]-[demo]-[c1] [QA] 结论：通过"
        pager = self.use(FakeComments(rows))
        self.assertTrue(self.ask())
        self.assertEqual(pager.requests, [1, 2, 3],
                         "the walk reads until the QA row is seen")

    def test_bare_marker_after_page_one_is_found(self):
        rows = comments(150)
        rows[149]["body"] = "[QA] 通过"
        self.use(FakeComments(rows))
        self.assertTrue(self.ask())

    def test_marker_only_counts_on_the_first_non_empty_line(self):
        rows = comments(5)
        rows[2]["body"] = "前言\n[QA] 埋在正文里"
        self.use(FakeComments(rows))
        self.assertFalse(self.ask())

    def test_a_blank_leading_line_does_not_hide_the_marker(self):
        rows = comments(5)
        rows[2]["body"] = "\n   \n  [QA] 通过\n细节"
        self.use(FakeComments(rows))
        self.assertTrue(self.ask())


class ADeadPageIsNotNoQa(Case):
    def test_page_two_failure_raises(self):
        self.use(FakeComments(comments(250), fail_pages={2}))
        with self.assertRaises(SystemExit) as caught:
            self.ask()
        self.assertIn("没有读完", str(caught.exception))

    def test_the_failure_keeps_the_original_cause_text(self):
        self.use(FakeComments(comments(250), fail_pages={2}))
        with self.assertRaises(SystemExit) as caught:
            self.ask()
        self.assertIn("502", str(caught.exception))


class NoQaAnywhereIsFalse(Case):
    def test_a_history_without_qa_answers_false(self):
        pager = self.use(FakeComments(comments(250)))
        self.assertFalse(self.ask())
        self.assertEqual(pager.requests, [1, 2, 3],
                         "False is only honest after the whole history was read")

    def test_an_empty_history_answers_false(self):
        self.use(FakeComments([]))
        self.assertFalse(self.ask())


if __name__ == "__main__":
    unittest.main()
