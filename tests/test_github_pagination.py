"""P4-4: one shared Link walk, and "list it all" kept apart from "consume now".

The two defects pinned here are both silent:

* a listing read as one page makes a 205-issue repository look like a
  100-issue one, so an absent number reads as a closed issue (#178);
* a page that fails mid-listing, folded into the pages that did arrive, makes
  page 1 of 3 look like the whole listing.

So the checks are counter-examples, not happy paths:

* 205 open issues are all listed, ``listing_complete()`` is True, and the
  consumption cap still limits this round (``listing_truncated()``);
* a dead page 2 raises and returns nothing, and the raised text still reads as
  the transient failure it was;
* a full page with no ``Link`` is not the end of the listing.

Nothing here reaches GitHub: ``_get_with_headers`` is replaced on a
``LiveSource`` subclass, so the real ``_get_listing`` / ``issues_with_labels``
and the real walk run.

Run: ``python -m pytest tests/test_github_pagination.py -q``
"""
from __future__ import annotations

import unittest

from super_agent.engine_parts import source_faults
from super_agent.github import pagination
from super_agent.github.errors import SourceError
from super_agent.github.source import LiveSource


class FakeIssues(LiveSource):
    """``LiveSource`` over an in-memory open-issue listing that speaks ``Link``.

    Reproduces the measured API shape: pages of ``per_page`` rows, ``Link``
    carrying ``rel="next"`` and ``rel="last"``, and a page that can be made to
    fail. ``held`` numbers carry the hold label so the filter is exercised too.
    """

    def __init__(self, numbers, *, per_page=100, fail_pages=(),
                 link=True):
        super().__init__("owner/demo", token="tok")
        self.numbers = list(numbers)
        self.per_page = per_page
        self.page_size = per_page
        self.fail_pages = set(fail_pages)
        self.link = link
        self.requests: list[dict] = []

    def page_count(self) -> int:
        return max(1, -(-len(self.numbers) // self.per_page))

    def fetch_absolute(self, url: str, **_kw):
        """The ``rel="next"`` link, followed verbatim.

        GitHub answers ``page=11`` with 422 on every large repository and puts
        an ``after=`` cursor in the link instead; the walk follows the URL, so
        the fake must serve both shapes or it would test a walk nobody runs.
        """
        from urllib.parse import parse_qs, urlsplit
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if "page" in query:
            query["page"] = int(query["page"])
        return self._get_with_headers("/repos/owner/demo/issues", query)

    def _get_with_headers(self, path, query=None):
        query = dict(query or {})
        self.requests.append(query)
        page = int(query.get("page") or 1)
        if page in self.fail_pages:
            raise SourceError(f"TimeoutError: no response within 15.0s (page {page})")
        start = (page - 1) * self.per_page
        chunk = self.numbers[start:start + self.per_page]
        body = [{"number": n, "title": f"t{n}", "labels": []} for n in chunk]
        headers = {}
        total = self.page_count()
        if self.link and page < total:
            base = f"https://api.github.com/repos/owner/demo/issues?per_page={self.per_page}"
            headers["Link"] = (f'<{base}&page={page + 1}>; rel="next", '
                               f'<{base}&page={total}>; rel="last"')
        return body, headers


class TheWholeListingIsRead(unittest.TestCase):
    """Counter-example: one page is not the listing."""

    def test_205_open_issues_are_all_listed(self):
        src = FakeIssues(range(1, 206))
        got = src.issues(limit=10_000)
        self.assertEqual(len(got), 205)
        self.assertEqual(got[0], 1)
        self.assertEqual(got[-1], 205)
        self.assertTrue(src.listing_complete(),
                        "three pages were walked, so the listing is complete")
        self.assertEqual([q.get("page") for q in src.requests], [1, 2, 3])
        self.assertFalse(src.listing_truncated())

    def test_the_consumption_cap_still_limits_this_round(self):
        src = FakeIssues(range(1, 206))
        got = src.issues(limit=100)
        self.assertEqual(len(got), 100, "the cap bounds this round's work")
        self.assertTrue(src.listing_complete(),
                        "the listing was read to its end")
        self.assertTrue(src.listing_truncated(),
                        "complete but not all consumed is the truncation fact")

    def test_a_capped_round_still_knows_the_issue_beyond_the_cap(self):
        """The labels map covers the whole listing, not just the prefix."""
        src = FakeIssues(range(1, 206))
        numbers, labels = src.issues_with_labels(limit=100)
        self.assertNotIn(205, numbers)
        self.assertIn(205, labels,
                      "a later flow() for an uncapped issue must not refetch")

    def test_a_short_listing_is_not_called_truncated(self):
        src = FakeIssues(range(1, 6))
        self.assertEqual(src.issues(limit=100), [1, 2, 3, 4, 5])
        self.assertTrue(src.listing_complete())
        self.assertFalse(src.listing_truncated(),
                         "a short listing and a capped round are different answers")

    def test_held_issues_are_skipped_but_still_listed(self):
        src = FakeIssues(range(1, 206))
        src.on_hold_labels = ("stage:on-hold",)
        src._get_with_headers = self._with_held(src._get_with_headers)
        got = src.issues(limit=10_000)
        self.assertEqual(len(got), 204)
        self.assertNotIn(7, got)

    @staticmethod
    def _with_held(inner):
        def call(path, query=None):
            body, headers = inner(path, query)
            for row in body:
                if row["number"] == 7:
                    row["labels"] = [{"name": "stage:on-hold"}]
            return body, headers
        return call


class ADEadPageIsNotAShortListing(unittest.TestCase):
    """Counter-example: page 1 of 3 is not the listing when page 2 died."""

    def test_a_failed_second_page_raises_and_returns_nothing(self):
        src = FakeIssues(range(1, 206), fail_pages={2})
        with self.assertRaises(pagination.PageFetchFailed) as caught:
            src.issues(limit=10_000)
        self.assertEqual(caught.exception.page, 2)
        self.assertFalse(src.listing_complete(),
                         "a walk that never finished proves nothing")
        self.assertEqual([q.get("page") for q in src.requests], [1, 2],
                         "the failure happened on the page it asked for")

    def test_the_error_still_reads_as_the_transient_failure_it_was(self):
        """Wrapping the message would turn a timeout into a fatal stop."""
        src = FakeIssues(range(1, 206), fail_pages={2})
        with self.assertRaises(SourceError) as caught:
            src.issues(limit=10_000)
        self.assertIsInstance(caught.exception, SourceError,
                              "existing except SourceError handlers keep working")
        self.assertEqual(source_faults.classify(caught.exception), "transient")

    def test_the_pages_that_arrived_are_not_handed_back(self):
        src = FakeIssues(range(1, 206), fail_pages={3})
        with self.assertRaises(pagination.PageFetchFailed):
            src.issues_with_labels(limit=10_000)
        self.assertEqual(src._labels_by_issue, {},
                         "a failed walk must not populate the label cache")

    def test_a_failed_round_does_not_keep_the_previous_rounds_proof(self):
        """``complete`` is about *this* read, so a dead page clears it."""
        src = FakeIssues(range(1, 206))
        src.issues(limit=10_000)
        self.assertTrue(src.listing_complete())
        src.fail_pages = {2}
        with self.assertRaises(pagination.PageFetchFailed):
            src.issues(limit=10_000)
        self.assertFalse(src.listing_complete(),
                         "last round's complete=True must not outlive the read")
        self.assertFalse(src.listing_truncated())
        self.assertEqual(src.listing_pages(), [],
                         "a failed walk leaves no page entries behind")
        self.assertIn("page 2", src.listing_reason())


class TheWalkKnowsWhatItProved(unittest.TestCase):
    """The shared walk, driven directly so its claims are not inferred."""

    def _walk(self, rows, *, page_size, max_pages=10, headers_of=None):
        def page_of(n, url=None):
            chunk = rows[(n - 1) * page_size:n * page_size]
            return len(chunk), chunk, (headers_of or (lambda _n: {}))(n)

        return pagination.walk_pages(page_of, page_size=page_size,
                                     max_pages=max_pages)

    @staticmethod
    def _links(total, page):
        base = "https://api.github.com/x?per_page=2"
        if page >= total:
            return {}
        return {"Link": f'<{base}&page={page + 1}>; rel="next", '
                        f'<{base}&page={total}>; rel="last"'}

    def test_a_short_page_ends_the_listing(self):
        walked = self._walk(list(range(1, 4)), page_size=2)
        self.assertTrue(walked.complete)
        self.assertEqual(len(walked), 3)

    def test_a_full_page_without_link_is_followed_once(self):
        """A full page is never by itself proof that the listing ended."""
        walked = self._walk(list(range(1, 5)), page_size=2)
        self.assertTrue(walked.complete, "4 rows in pages of 2 ends on a short page")
        self.assertEqual([p["page"] for p in walked.pages], [1, 2, 3])

    def test_a_full_page_with_the_budget_spent_is_not_complete(self):
        walked = self._walk(list(range(1, 201)), page_size=100, max_pages=1)
        self.assertFalse(walked.complete,
                         "a full page plus an exhausted budget proves nothing")
        self.assertEqual(len(walked), 100)

    def test_a_link_loop_is_an_error_not_an_infinite_walk(self):
        def page_of(n, url=None):
            return 2, [{"id": n}], {"Link": '<https://api.github.com/x?page=1>; '
                                            'rel="next"'}

        with self.assertRaises(SourceError):
            pagination.walk_pages(page_of, page_size=2)

    def test_link_parsing_reads_next_and_last(self):
        parsed = pagination.link_pages({"link": '<https://x?page=3>; rel="next", '
                                                '<https://x?page=9>; rel="last"'})
        self.assertEqual(parsed, {"next": 3, "last": 9})

    def test_a_missing_link_header_is_an_empty_map(self):
        self.assertEqual(pagination.link_pages({}), {})


class TheNextLinkIsFollowedAsAUrl(unittest.TestCase):
    """Past GitHub's page-number limit the link carries a cursor, not a page.

    Measured 2026-12-10: ``page=11`` on the issues listing answers **422**
    ("pagination with the page parameter is not supported for large datasets,
    please use cursor based pagination") for every repository, while the
    ``rel="next"`` link beside it carries ``after=<cursor>``. A walk that
    rebuilt the query from the page number therefore could never read a
    listing longer than 1000 rows.
    """

    def test_the_cursor_link_is_what_gets_read(self):
        seen: list[str | None] = []

        def page_of(n, url=None):
            seen.append(url)
            if n == 1:
                link = ('<https://api.github.com/x?per_page=2&page=2'
                        '&after=CURSOR%3D%3D>; rel="next"')
                return 2, [{"id": 1}, {"id": 2}], {"Link": link}
            return 1, [{"id": 3}], {}

        walked = pagination.walk_pages(page_of, page_size=2, max_pages=5)
        self.assertTrue(walked.complete)
        self.assertEqual([r["id"] for r in walked.rows], [1, 2, 3])
        self.assertEqual(seen, [None, "https://api.github.com/x?per_page=2"
                                      "&page=2&after=CURSOR%3D%3D"],
                         "page 2 must be read through the cursor URL, not rebuilt")
        self.assertEqual(walked.pages[1].get("via"), "link-url")

    def test_a_link_without_the_page_parameter_is_still_followed(self):
        def page_of(n, url=None):
            if n == 1:
                return 1, [{"id": 1}], {
                    "Link": '<https://api.github.com/x?after=ONLYCURSOR>; rel="next"'}
            return 0, [], {}

        walked = pagination.walk_pages(page_of, page_size=2, max_pages=5)
        self.assertEqual(len(walked), 1)
        self.assertTrue(walked.complete)

    def test_a_short_page_that_still_names_a_next_page_is_not_the_end(self):
        """Cursor walks can serve short pages between full ones."""
        def page_of(n, url=None):
            if n == 1:
                return 2, [{"id": 1}, {"id": 2}], {
                    "Link": '<https://api.github.com/x?page=2>; rel="next"'}
            if n == 2:
                return 1, [{"id": 3}], {
                    "Link": '<https://api.github.com/x?page=3>; rel="next"'}
            return 1, [{"id": 4}], {}

        walked = pagination.walk_pages(page_of, page_size=2, max_pages=5)
        self.assertEqual([r["id"] for r in walked.rows], [1, 2, 3, 4])
        self.assertTrue(walked.complete)

    def test_link_urls_reads_every_rel(self):
        urls = pagination.link_urls({
            "Link": '<https://x?page=2&after=A>; rel="next", '
                    '<https://x?page=9&after=Z>; rel="last"'})
        self.assertEqual(urls["next"], "https://x?page=2&after=A")
        self.assertEqual(urls["last"], "https://x?page=9&after=Z")


if __name__ == "__main__":
    unittest.main()
