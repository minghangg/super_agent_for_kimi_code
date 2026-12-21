"""The three-layer skeleton describes real objects, not a wish (#206).

This batch added protocols only: ``super_agent/datasources/__init__.py`` and
``super_agent/runtimes/__init__.py``, plus the four documents under
``docs/architecture/``. Nothing was migrated and no existing import changed.

So these tests pin the **mechanism**, never the prose:

* each existing read source satisfies the source protocol;
* the GitHub adapter forwards instead of re-implementing;
* the protocol checks reject shapes that would lose the cursor;
* every registered runtime (today: none) really satisfies the runtime protocol.

They do not assert on document wording. ``session_contract`` §9 forbids that for
rules; the same reason applies here — a reworded paragraph must not turn a test
red.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import datasources, runtimes
from super_agent.github import source as gh_source


def _fixture(tmp: Path) -> Path:
    """A one-issue fixture; the comment carries the six contract keys."""
    path = tmp / "fixture.json"
    path.write_text(json.dumps({
        "issues": {
            "7": {
                "title": "一个标题",
                "state": "open",
                "labels": ["flow:standard"],
                "comments": [
                    {"id": 11, "body": "[wk-a]-[完工]-[pm-b]-[p]-[123]",
                     "author": "safkc-bot", "created_at": "2026-12-06T00:00:00Z"},
                ],
            },
        },
    }, ensure_ascii=False), encoding="utf-8")
    return path


class ExistingSourcesFitTheProtocol(unittest.TestCase):
    """The protocol is a description of what is already there."""

    def test_live_source_answers_every_method(self):
        live = gh_source.LiveSource("owner/repo", token="")
        self.assertEqual(datasources.check_source(live), [])

    def test_null_source_answers_every_method(self):
        self.assertEqual(datasources.check_source(gh_source.NullSource()), [])

    def test_fixture_source_answers_every_method(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = gh_source.FixtureSource(_fixture(Path(tmp)))
            self.assertEqual(datasources.check_source(src), [])

    def test_broken_source_is_reported_not_silently_accepted(self):
        """``BrokenSource`` has no ``flow``; saying so beats pretending."""
        problems = datasources.check_source(gh_source.BrokenSource("坏源"))
        self.assertTrue(problems, "a stand-in for a failed source is not a source")
        self.assertIn("flow", problems[0])


class AdapterForwards(unittest.TestCase):
    """The GitHub adapter is a seam: same answers, no added behaviour."""

    def test_adapter_answers_like_the_wrapped_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            inner = gh_source.FixtureSource(_fixture(Path(tmp)))
            wrapped = datasources.GithubIssueSource(inner)
            self.assertEqual(datasources.check_source(wrapped), [])
            listing = wrapped.issues()
            self.assertEqual(list(listing.numbers), inner.issues())
            self.assertTrue(listing.complete)
            self.assertEqual(list(wrapped.comments(7)), inner.comments(7))
            self.assertEqual(wrapped.title(7), inner.title(7))
            self.assertEqual(wrapped.flow(7), inner.flow(7))
            self.assertEqual(wrapped.issue_state(7), inner.issue_state(7))
            self.assertEqual(wrapped.provider, "github")

    def test_adapter_refuses_an_incomplete_source_at_construction(self):
        with self.assertRaises(TypeError):
            datasources.GithubIssueSource(gh_source.BrokenSource("坏源"))


class CommentContract(unittest.TestCase):
    """Six keys, of which ``id`` is the cursor."""

    def test_the_fixture_rows_carry_every_contract_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = gh_source.FixtureSource(_fixture(Path(tmp))).comments(7)
        self.assertEqual(datasources.check_comments(rows), [])

    def test_a_row_without_an_id_is_refused(self):
        rows = [{"issue": 7, "body": "", "author": "", "created_at": "",
                 "session_key": ""}]
        problems = datasources.check_comments(rows)
        self.assertTrue(problems)
        self.assertIn("id", problems[0])

    def test_an_empty_listing_is_fine_not_a_failure(self):
        """No comments is an answer; a bad shape is a problem."""
        self.assertEqual(datasources.check_comments([]), [])


class RuntimeProtocol(unittest.TestCase):
    """No implementation exists yet, and the check must say so."""

    def test_a_partial_object_is_reported_with_the_missing_methods(self):
        class OnlyStatus:
            provider = "stub"

            def status(self, sid):
                return {}

        problems = runtimes.check_runtime(OnlyStatus())
        self.assertTrue(problems)
        for name in ("start_session", "send", "wait"):
            self.assertIn(name, problems[0])

    def test_a_complete_object_passes(self):
        class Complete:
            provider = "stub"

            def start_session(self, name, *, cwd, prompt=""):
                return "sid"

            def send(self, sid, text):
                return None

            def wait(self, sid, *, timeout_s):
                return {"state": "done"}

            def steer(self, sid, text):
                return None

            def abort(self, sid):
                return None

            def archive(self, sid):
                return None

            def status(self, sid):
                return {"busy": False}

            def profile(self, sid, *, model="", effort="", permission=""):
                return {"model": model}

        self.assertEqual(runtimes.check_runtime(Complete()), [])

    def test_profile_is_part_of_the_protocol(self):
        """#206 follow-up: console.py already controls profiles, so a runtime
        that lacks ``profile`` is not complete — the check must name it."""

        class NoProfile:
            provider = "stub"

            def start_session(self, name, *, cwd, prompt=""):
                return "sid"

            def send(self, sid, text):
                return None

            def wait(self, sid, *, timeout_s):
                return {"state": "done"}

            def steer(self, sid, text):
                return None

            def abort(self, sid):
                return None

            def archive(self, sid):
                return None

            def status(self, sid):
                return {"busy": False}

        problems = runtimes.check_runtime(NoProfile())
        self.assertTrue(problems)
        self.assertIn("profile", problems[0])

    def test_every_registered_runtime_satisfies_the_protocol(self):
        """Holds vacuously today, and stops a registration from being a claim."""
        for name, factory in runtimes.RUNTIME_NAMES.items():
            with self.subTest(runtime=name):
                built = factory() if isinstance(factory, type) else factory
                self.assertEqual(runtimes.check_runtime(built), [])


class ProtocolsAreNotRuntimeCheckable(unittest.TestCase):
    """#206 r2 P1-1: the docs once claimed ``isinstance`` works. It does not.

    Pinning the *absence* looks odd, so the reason is here: making these two
    protocols runtime-checkable would answer a weaker question (method names,
    never signatures), and the documents would have to say so. The test keeps
    the documented claim and the behaviour from drifting apart again.
    """

    def test_issue_source_refuses_isinstance(self):
        with self.assertRaises(TypeError):
            isinstance(gh_source.NullSource(), datasources.IssueSource)

    def test_runtime_refuses_isinstance(self):
        with self.assertRaises(TypeError):
            isinstance(object(), runtimes.Runtime)

    def test_check_source_is_the_supported_shape_question(self):
        """The replacement for ``isinstance`` must actually answer."""
        self.assertEqual(datasources.check_source(gh_source.NullSource()), [])


class ShapeChecksStayInSync(unittest.TestCase):
    """#206 r2 P1-2 and P2-6: one list, one implementation."""

    def test_a_four_method_source_is_not_enough(self):
        """``paged`` and ``title`` are mandatory; the docs used to say otherwise."""
        class Four:
            provider = "obs"

            def issues(self, limit=20):
                return []

            def comments(self, issue):
                return []

            def flow(self, issue):
                return ""

            def issue_state(self, issue):
                return "unknown"

        problems = datasources.check_source(Four())
        self.assertTrue(problems)
        self.assertIn("paged", problems[0])
        self.assertIn("title", problems[0])

    def test_the_adapter_and_the_check_share_one_missing_method_list(self):
        """Both call ``missing_methods``; neither keeps a private copy."""
        class OnlyIssues:
            provider = "half"

            def issues(self, limit=20):
                return []

        checked = datasources.check_source(OnlyIssues())
        with self.assertRaises(TypeError):
            datasources.GithubIssueSource(OnlyIssues())
        missing = datasources.missing_methods(OnlyIssues(), datasources.SOURCE_METHODS)
        for name in missing:
            self.assertIn(name, checked[0])

    def test_runtime_names_is_a_mapping_not_a_sequence(self):
        """#206 r2 P2-1: the docs said "empty tuple" while the code is a dict."""
        self.assertIsInstance(runtimes.RUNTIME_NAMES, dict)


class DocumentsExist(unittest.TestCase):
    """Four documents were the deliverable; their existence is the mechanism."""

    def test_the_four_architecture_pages_are_tracked(self):
        root = Path(__file__).resolve().parent.parent / "docs" / "architecture"
        for name in ("README.md", "platforms.md", "datasources.md",
                     "runtimes.md"):
            with self.subTest(doc=name):
                self.assertTrue((root / name).is_file(), f"缺 {name}")


if __name__ == "__main__":
    unittest.main()
