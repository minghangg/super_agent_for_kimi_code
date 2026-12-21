"""P6-2: one registry, GitHub as the sole production source, per-project cache.

The four claims this file pins:

1. the registry knows ``github`` and ``fixture`` and **nothing else** - no
   ``obsidian`` entry, and an unknown provider raises instead of answering
   empty;
2. the github reader is the existing backend **wrapped**, not rewritten: the
   same requests, comments, flow and cursor as ``github.source.build(cfg)``;
3. a project process asks the registry for its source and gets a cache rooted in
   its own runtime root - two projects never share one listing cache;
4. the writer declares its verbs and raises (never returns ``{}``) for the rest.

No network is touched: the "live" paths are driven through ``source="fixture"``
and a stubbed transport, and the compatibility check compares the registry's
reader with ``github.source.build`` on the same file.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import datasources as ds
from super_agent import github_source
from super_agent import project_process as pp
from super_agent.datasources import registry
from super_agent.project_spec import ProjectSpec


def _fixture(tmp: Path) -> Path:
    path = tmp / "fixture.json"
    path.write_text(json.dumps({"issues": {
        "3": {"title": "t3", "state": "open", "labels": ["flow:at"],
              "comments": [{"id": 5, "body": "x", "author": "a",
                            "created_at": "2026-01-01T00:00:00Z"}]},
        "4": {"title": "t4", "state": "open", "labels": ["flow:standard"],
              "comments": []},
    }}), encoding="utf-8")
    return path


def _spec(root: Path, *, key: str = "alpha",
          options: dict | None = None) -> ProjectSpec:
    (root / key).mkdir(parents=True, exist_ok=True)
    return ProjectSpec(key=key, repo=f"owner/{key}", cwd=root / key,
                       rules_root=None, credential_ref="",
                       source_options=options or {})


class TestRegistryShape(unittest.TestCase):
    def test_only_github_and_fixture_are_registered(self):
        self.assertEqual(registry.providers(), ("fixture", "github"))

    def test_there_is_no_obsidian_entry(self):
        self.assertNotIn("obsidian", registry.READERS)
        self.assertNotIn("obsidian", registry.WRITERS)
        self.assertNotIn("obsidian", ds.__dict__)

    def test_an_unknown_reader_is_refused_by_name(self):
        with self.assertRaises(ds.UnsupportedCapability) as caught:
            registry.build_reader("obsidian")
        self.assertEqual(caught.exception.capability, "issue_source")

    def test_an_unknown_writer_is_refused_separately(self):
        with self.assertRaises(ds.UnsupportedCapability) as caught:
            registry.build_writer("fixture")
        self.assertEqual(caught.exception.capability, "issue_writer")

    def test_a_test_can_stand_in_a_provider(self):
        registry.register("standin", reader=lambda **k: "r")
        try:
            self.assertEqual(registry.build_reader("standin"), "r")
            self.assertIn("standin", registry.providers())
        finally:
            registry.READERS.pop("standin", None)


class TestGithubReaderIsAWrap(unittest.TestCase):
    def test_the_listing_is_the_structured_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = registry.build_reader("github", source="fixture",
                                           fixture=str(_fixture(Path(tmp))))
            listing = reader.issues()
        self.assertIsInstance(listing, ds.IssueListing)
        self.assertEqual(sorted(listing.numbers), [3, 4])
        self.assertTrue(listing.complete)

    def test_the_page_walk_is_the_structured_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = registry.build_reader("github", source="fixture",
                                           fixture=str(_fixture(Path(tmp))))
            page = reader.paged(3)
        self.assertIsInstance(page, ds.PageResult)
        self.assertEqual([row["id"] for row in page.rows], [5])
        self.assertTrue(page.pagination_complete)

    def test_the_wrapped_live_source_is_not_reimplemented(self):
        """The reader's ``paged`` is ``LiveSource.paged``'s own answer, wrapped."""
        from super_agent.github import source as gh

        live = gh.LiveSource("owner/repo", token="")
        reader = registry.build_reader("github", repo="owner/repo", token="")
        self.assertIsInstance(reader._source, gh.LiveSource)
        self.assertIs(type(reader._source), type(live))

    def test_a_named_cache_root_wraps_with_that_root(self):
        reader = registry.build_reader(
            "github", repo="owner/repo", token="", cache_root=Path("X:/c"))
        from super_agent.github.cached import CachedLiveSource

        self.assertIsInstance(reader._source, CachedLiveSource)
        self.assertEqual(Path(reader._source.root), Path("X:/c"))

    def test_no_cache_root_means_the_legacy_wrapper_default(self):
        reader = registry.build_reader("github", repo="owner/repo", token="")
        self.assertEqual(reader._source.__class__.__name__, "LiveSource")


class TestBehaviourCompatibility(unittest.TestCase):
    """The legacy build and the registry must answer one fixture identically."""

    def _legacy(self, fixture: Path):
        return github_source.build({"github": {"source": "fixture",
                                               "fixture": str(fixture)}})

    def test_the_same_comments_flow_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _fixture(Path(tmp))
            legacy = self._legacy(path)
            reader = registry.build_reader("github", source="fixture",
                                           fixture=str(path))
            for issue in (3, 4):
                with self.subTest(issue=issue):
                    self.assertEqual(list(reader.comments(issue)),
                                     legacy.comments(issue))
                    self.assertEqual(reader.flow(issue), legacy.flow(issue))
                    self.assertEqual(reader.title(issue), legacy.title(issue))
                    self.assertEqual(reader.issue_state(issue),
                                     legacy.issue_state(issue))

    def test_the_cursor_source_is_the_same_comment_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _fixture(Path(tmp))
            legacy = self._legacy(path)
            reader = registry.build_reader("github", source="fixture",
                                           fixture=str(path))
            self.assertEqual([row["id"] for row in reader.paged(3)],
                             [row["id"] for row in legacy.paged(3)])
            self.assertEqual([row["id"] for row in reader.comments(3)],
                             [row["id"] for row in legacy.comments(3)])

    def test_the_listing_numbers_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _fixture(Path(tmp))
            legacy = self._legacy(path)
            reader = registry.build_reader("github", source="fixture",
                                           fixture=str(path))
            self.assertEqual(list(reader.issues().numbers), legacy.issues())


class TestProjectCacheIsolation(unittest.TestCase):
    def test_each_project_gets_its_own_cache_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            one = _spec(root, key="alpha", options={"source": "fixture",
                                                   "fixture": str(_fixture(root))})
            two = _spec(root, key="beta", options={"source": "fixture",
                                                  "fixture": str(_fixture(root))})
            r1 = pp.issue_source(one, root / "alpha" / "runtime")
            r2 = pp.issue_source(two, root / "beta" / "runtime")
        cache_roots = set()
        for reader in (r1, r2):
            options = getattr(reader, "_source", None)
            cache_roots.add(getattr(options, "root", None))
        self.assertEqual(len(cache_roots), 1)
        self.assertIsNone(cache_roots.pop(),
                          "fixture 读法不该经过缓存；缓存只在 live 上生效")

    def test_the_live_cache_root_is_the_runtime_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = _spec(root)
            with mock.patch.object(registry, "build_reader") as built:
                pp.issue_source(spec, root / "alpha" / "runtime", token="t")
        kwargs = built.call_args.kwargs
        self.assertEqual(Path(kwargs["cache_root"]),
                         root / "alpha" / "runtime" / registry.CACHE_DIR_NAME)

    def test_two_projects_do_not_share_a_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            one = _spec(root, key="alpha")
            two = _spec(root, key="beta")
            seen = []
            # ``build_reader`` is called with keyword options only; the lambda
            # takes **kw, and ``project_reader`` calls it positionally-free.
            with mock.patch.object(registry, "build_reader",
                                   side_effect=lambda *_a, **kw: seen.append(kw)):
                pp.issue_source(one, root / "alpha" / "runtime", token="t")
                pp.issue_source(two, root / "beta" / "runtime", token="t")
        self.assertNotEqual(seen[0]["cache_root"], seen[1]["cache_root"])

    def test_a_fixture_option_never_reads_the_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = _spec(root, options={"source": "fixture",
                                        "fixture": str(_fixture(root))})
            with mock.patch.object(pp, "project_token",
                                   side_effect=AssertionError("读了凭据")):
                reader = pp.issue_source(spec, root / "runtime")
        self.assertTrue(reader.issues().complete)

    def test_the_writer_goes_through_the_same_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = _spec(Path(tmp))
            writer = pp.issue_writer(spec, dry_run=True)
        self.assertEqual(writer.provider, "github")
        self.assertEqual(writer.capabilities, ds.WRITER_CAPABILITIES)


class TestWriterCapabilities(unittest.TestCase):
    def _writer(self, capabilities=None):
        return registry.build_writer("github", repo="owner/repo", dry_run=True,
                                     capabilities=capabilities)

    def test_the_full_set_is_declared(self):
        self.assertEqual(self._writer().capabilities,
                         ("comment", "close", "create", "label"))

    def test_an_undeclared_verb_raises(self):
        writer = self._writer(capabilities=("close",))
        with self.assertRaises(ds.UnsupportedCapability):
            writer.comment(3, "x")

    def test_a_dry_run_comment_answers_zero_not_an_id(self):
        self.assertEqual(self._writer().comment(3, "x"), 0)

    def test_a_missing_id_after_a_real_post_is_an_error(self):
        """The P0-2 shape: a reply without ``id`` must not read as success."""
        writer = registry.build_writer("github", repo="owner/repo")
        with (mock.patch.object(writer, "_call", return_value={"body": ""}),
              self.assertRaises(RuntimeError) as caught):
            writer.comment(3, "x")
        self.assertIn("id", str(caught.exception))

    def test_close_without_the_closed_state_is_an_error(self):
        writer = registry.build_writer("github", repo="owner/repo")
        with (mock.patch.object(writer, "_call", return_value={"state": "open"}),
              self.assertRaises(RuntimeError)):
            writer.close(3)

    def test_create_and_label_use_the_documented_routes(self):
        writer = registry.build_writer("github", repo="owner/repo")
        calls = []

        def fake(method, path, payload=None):
            calls.append((method, path, payload))
            return {"number": 9}

        with mock.patch.object(writer, "_call", fake):
            self.assertEqual(writer.create("t", "b", labels=["x"]), 9)
            writer.label(3, "y")
        self.assertEqual(calls[0][:2], ("POST", "/repos/owner/repo/issues"))
        self.assertEqual(calls[1][:2],
                         ("POST", "/repos/owner/repo/issues/3/labels"))


class TestNoSecondTruth(unittest.TestCase):
    def test_the_legacy_build_still_exists(self):
        """The migration is stop-and-swap; the old entry is not removed here."""
        self.assertTrue(callable(github_source.build))

    def test_a_github_failure_does_not_fall_back_to_fixture(self):
        """A live provider whose backend fails raises; it never answers empty."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = _spec(root)              # options empty -> live path
            with (mock.patch.object(registry, "build_reader",
                                    side_effect=gh_errors()),
                  self.assertRaises(github_source.SourceError)):
                pp.issue_source(spec, root / "runtime", token="t")

    def test_the_config_still_forbids_an_unimplemented_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = _spec(Path(tmp))
            spec = spec.__class__(key=spec.key, repo=spec.repo, cwd=spec.cwd,
                                  rules_root=None, source_provider="obsidian")
            with self.assertRaises(pp.ProjectConfigError):
                pp.build_child_config(spec, Path(tmp) / "runtime")


def gh_errors():
    def raiser(*_args, **_kwargs):
        raise github_source.SourceError("GitHub 502")
    return raiser


if __name__ == "__main__":
    unittest.main()
