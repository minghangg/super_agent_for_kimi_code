"""P6-1: the IssueSource contract carries its completeness, it does not imply it.

The defect this closes: a source that read only the first page answered with a
plain ``list``, and every consumer read static rows as the whole listing - the
AT gate approved a package whose missing pages could hold a newer revision.

Four properties, each with a case:

1. ``paged()``/``comments()`` answer :class:`PageResult` (five fields), and a
   bare list is refused;
2. ``issues()`` answers :class:`IssueListing`; a plain list is refused;
3. ``check_source(..., sample_issue=N)`` probes the shapes, and the
   **truncated-page counter-example** is reported;
4. ``IssueWriter`` declares capabilities and raises
   :class:`UnsupportedCapability` for the rest.

Compatibility is proven separately: ``FixtureSource`` is a declared
whole-listing source, ``NullSource`` declares "no claim", ``BrokenSource`` still
raises the same error type, and ``LiveSource`` still passes the method check.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import datasources as ds
from super_agent import paged_comments
from super_agent.github import source as gh


def _fixture(tmp: Path) -> Path:
    path = tmp / "fixture.json"
    path.write_text(json.dumps({"issues": {"7": {
        "title": "t", "state": "open", "labels": ["flow:standard"],
        "comments": [{"id": 11, "body": "x", "author": "a",
                      "created_at": "2026-01-01T00:00:00Z"}]}}}), encoding="utf-8")
    return path


def _row(issue: int = 7, cid: int = 11) -> dict:
    return {"id": cid, "issue": issue, "body": "x", "author": "a",
            "created_at": "2026-01-01T00:00:00Z", "session_key": ""}


class _TruncatedSource:
    """The counter-example: page 1 only, answered as if it were the listing."""

    provider = "fake"

    def __init__(self, rows=None) -> None:
        self.rows = list(rows if rows is not None else [_row()])

    def issues(self, limit: int = 20) -> list[int]:
        return [7]

    def comments(self, issue: int) -> list[dict]:
        return list(self.rows)

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        return list(self.rows)            # first page, no claim at all

    def title(self, issue: int) -> str:
        return "t"

    def flow(self, issue: int) -> str:
        return "standard"

    def issue_state(self, issue: int) -> str:
        return "open"


class _WholeSource(_TruncatedSource):
    """The same rows, this time declaring what the walk proved."""

    def issues(self, limit: int = 20) -> ds.IssueListing:
        return ds.IssueListing([7], complete=True)

    def comments(self, issue: int) -> ds.PageResult:
        return ds.PageResult(rows=list(self.rows), pagination_complete=True,
                             contiguous=True)

    def paged(self, issue: int, *, since_id: int = 0, max_pages: int = 10):
        return ds.PageResult(rows=list(self.rows), pagination_complete=True,
                             contiguous=True)


class TestPageResultShape(unittest.TestCase):
    def test_five_fields_and_defaults(self):
        result = ds.PageResult()
        for name in ("rows", "pagination_complete", "contiguous", "pages",
                     "stop_reason"):
            self.assertTrue(hasattr(result, name), name)
        self.assertFalse(result.pagination_complete)
        self.assertFalse(result.contiguous)
        self.assertEqual(result.stop_reason, "")

    def test_pagedcomments_normalise_to_the_same_shape(self):
        walked = paged_comments.PagedComments([_row()], complete=True,
                                              pages=[{"page": 1}], reason="")
        result = ds.as_page_result(walked)
        self.assertIsInstance(result, ds.PageResult)
        self.assertTrue(result.pagination_complete)
        self.assertTrue(result.contiguous)

    def test_a_bare_list_is_refused(self):
        with self.assertRaises(TypeError) as caught:
            ds.as_page_result([_row()])
        self.assertIn("list", str(caught.exception))

    def test_check_page_result_requires_a_reason_when_incomplete(self):
        problems = ds.check_page_result(ds.PageResult(rows=[_row()]))
        self.assertTrue(any("stop_reason" in p for p in problems))

    def test_check_page_result_rejects_bad_rows(self):
        bad = ds.PageResult(rows=[{"id": 1}], pagination_complete=True,
                            contiguous=True)
        problems = ds.check_page_result(bad)
        self.assertTrue(any("缺键" in p for p in problems))


class TestIssueListingShape(unittest.TestCase):
    def test_a_plain_list_is_not_a_listing(self):
        with self.assertRaises(TypeError):
            ds.as_issue_listing([7, 8])

    def test_an_incomplete_listing_needs_a_reason(self):
        problems = ds.check_issue_listing(ds.IssueListing([7]))
        self.assertTrue(any("reason" in p for p in problems))

    def test_a_full_listing_passes(self):
        self.assertEqual(
            ds.check_issue_listing(ds.IssueListing([7], {"7": ["flow:at"]},
                                                   complete=True)), [])


class TestTruncatedPageCounterExample(unittest.TestCase):
    """A source that returns only the first page must be judged incomplete."""

    def test_the_fake_source_is_reported(self):
        problems = ds.check_source(_TruncatedSource(), sample_issue=7)
        self.assertTrue(problems, "只返回第一页的假 source 被判为完整")
        joined = " ".join(problems)
        self.assertIn("paged", joined)
        self.assertIn("comments", joined)

    def test_the_same_rows_with_a_claim_pass(self):
        self.assertEqual(ds.check_source(_WholeSource(), sample_issue=7), [])

    def test_the_method_only_check_stays_cheap(self):
        """No ``sample_issue`` means no fetch: the truncated source passes."""
        self.assertEqual(ds.check_source(_TruncatedSource()), [])

    def test_the_adapter_refuses_the_truncated_source(self):
        with self.assertRaises(TypeError):
            ds.GithubIssueSource(_TruncatedSource()).paged(7)

    def test_the_at_gate_consumes_the_claim_not_the_rows(self):
        """The engine's AT gate reads ``history_is_complete``; a bare list is
        not evidence. This pins the consumer side of the contract."""
        from super_agent.engine_parts import claims as walk_claims

        bare = _TruncatedSource().paged(7)
        # A plain list carries no claim at all -> the consumer keeps its legacy
        # reading; the guard is the contract check above. The walk result is the
        # one that can *state* incompleteness, and the gate honours it:
        partial = ds.PageResult(rows=[_row()], pagination_complete=False,
                                contiguous=False, stop_reason="page budget")
        self.assertFalse(walk_claims.history_is_complete(partial))
        self.assertFalse(walk_claims.walk_covers_cursor(partial, 0))
        self.assertTrue(isinstance(bare, list))


class TestWriterCapabilities(unittest.TestCase):
    def test_an_undeclared_verb_raises(self):
        class ReadOnly:
            provider = "gh"
            capabilities = ()

            def comment(self, issue, body):
                ds.require_capability(self, "comment")

        with self.assertRaises(ds.UnsupportedCapability) as caught:
            ReadOnly().comment(7, "x")
        self.assertEqual(caught.exception.capability, "comment")

    def test_a_declared_verb_passes_the_guard(self):
        class Full:
            provider = "gh"
            capabilities = ("comment", "close", "create", "label")

            def comment(self, issue, body):
                ds.require_capability(self, "comment")
                return 1

        self.assertEqual(Full().comment(7, "x"), 1)

    def test_check_writer_names_unknown_capabilities(self):
        class Odd:
            provider = "gh"
            capabilities = ("comment", "pin")

            def comment(self, issue, body):
                return 1

        problems = ds.check_writer(Odd())
        self.assertTrue(any("pin" in p for p in problems))

    def test_check_writer_accepts_the_full_set(self):
        class Full:
            provider = "gh"
            capabilities = ds.WRITER_CAPABILITIES

            def comment(self, issue, body):
                return 1

            def close(self, issue):
                return None

            def create(self, title, body=""):
                return 1

            def label(self, issue, name):
                return None

        self.assertEqual(ds.check_writer(Full()), [])

    def test_the_exception_is_the_shared_one(self):
        """One class for every caller: the launcher's backend raises the same."""
        from super_agent.launcher_parts.backends import (
            UnsupportedCapability as BackendCapability,
        )

        self.assertIs(ds.UnsupportedCapability, BackendCapability)


class TestExistingSourcesStayCompatible(unittest.TestCase):
    def test_fixture_is_a_declared_whole_listing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            inner = gh.FixtureSource(_fixture(Path(tmp)))
            wrapped = ds.GithubIssueSource(inner)
            listing = wrapped.issues()
            self.assertEqual(list(listing.numbers), [7])
            self.assertTrue(listing.complete)
            page = wrapped.comments(7)
            self.assertIsInstance(page, ds.PageResult)
            self.assertTrue(page.pagination_complete)

    def test_null_declares_no_completeness(self):
        wrapped = ds.GithubIssueSource(gh.NullSource())
        self.assertEqual(list(wrapped.issues().numbers), [])
        self.assertFalse(wrapped.issues().complete,
                         "没有后端不能声称读全了")
        self.assertFalse(wrapped.paged(7).pagination_complete)

    def test_broken_still_raises_source_error(self):
        broken = gh.BrokenSource("坏源")
        for call in (lambda: broken.issues(), lambda: broken.comments(1),
                     lambda: broken.paged(1), lambda: broken.title(1),
                     lambda: broken.issue_state(1)):
            with self.assertRaises(gh.SourceError):
                call()

    def test_live_passes_the_method_check(self):
        self.assertEqual(ds.check_source(gh.LiveSource("o/r", token="")), [])

    def test_broken_is_still_reported_missing_flow(self):
        problems = ds.check_source(gh.BrokenSource("x"))
        self.assertIn("flow", problems[0])

    def test_the_protocol_still_refuses_isinstance(self):
        with self.assertRaises(TypeError):
            isinstance(gh.NullSource(), ds.IssueSource)

    def test_the_thread_key_carries_no_provider(self):
        from super_agent import issuekey

        key = issuekey.thread_key("Owner/Repo", 7)
        self.assertEqual(key, "owner/repo#7")
        self.assertNotIn("github", key.lower())


class TestNoObsidianImplementation(unittest.TestCase):
    def test_no_obsidian_source_exists(self):
        import super_agent.datasources as package

        names = [name for name in dir(package) if "obsidian" in name.lower()]
        self.assertEqual(names, [])

    def test_the_registry_has_no_obsidian_entry(self):
        from super_agent.launcher_parts import backends

        self.assertNotIn("obsidian", getattr(backends, "ISSUE_BACKENDS", {}))


if __name__ == "__main__":
    unittest.main()
