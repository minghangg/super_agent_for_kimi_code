"""P4-6: the architecture map is generated from the AST, not hand-counted.

The point of the ticket is that a navigation document must not carry facts a
person retypes. So these tests build a **throwaway package** in a temp directory
and check the generator's answers there -- adding a source, deleting a module,
public symbols, importers -- and only then touch the real checkout.

``docs/architecture/module_map.md`` is asserted current, never re-read for prose:
a stale map is a failed ``--check``, which is exactly what the delivery gate runs.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "architecture_map", ROOT / "tools" / "architecture_map.py")
    module = importlib.util.module_from_spec(spec)
    # ``dataclasses`` looks the class's module up in ``sys.modules`` while
    # decorating; a module loaded by path and never registered is ``None`` there.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


am = _load()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")


def _fixture(tmp: Path) -> tuple[Path, Path]:
    """A miniature package with one plugin, one importer and one private name."""
    root = tmp / "super_agent"
    _write(root / "__init__.py", '"""Fixture engine package."""\n')
    _write(root / "core.py", '''
        """Round orchestration for the fixture."""

        from .sources import obsidian

        __all__ = ["Round", "run"]

        _CACHE = {}


        class Round:
            """One round."""


        def run():
            return obsidian.ObsidianSource()


        def _hidden():
            return None
        ''')
    _write(root / "sources" / "__init__.py", '"""Fixture sources."""\n')
    _write(root / "sources" / "obsidian.py", '''
        """Obsidian issue source: reads a vault."""

        SOURCE_NAMES = {"obsidian": "ObsidianSource"}


        class ObsidianSource:
            """A read-only vault source."""

            provider = "obsidian"


        def build(cfg):
            return ObsidianSource()
        ''')
    _write(root / "platform_parts" / "__init__.py", '"""Platform selector."""\n')
    for platform in ("windows", "linux"):
        _write(root / "platform_parts" / platform / "__init__.py",
               f'"""{platform} implementation."""\n')
        _write(root / "platform_parts" / platform / "detect.py",
               '"""Which machine is this."""\n')
    output = tmp / "docs" / "architecture" / "module_map.md"
    return root, output


class GeneratedMap(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root, self.output = _fixture(self.tmp)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def build(self) -> str:
        return am.build_map(self.root, self.output)

    def test_a_new_source_file_appears_without_touching_a_number(self):
        """Acceptance 1: drop a source in, the map shows it."""
        before = self.build()
        self.assertNotIn("kafka", before)
        _write(self.root / "sources" / "kafka.py", '''
            """Kafka issue source: consumes a topic."""

            class KafkaSource:
                provider = "kafka"
            ''')
        after = self.build()
        self.assertIn("sources.kafka", after)
        self.assertIn("`KafkaSource`", after)
        self.assertIn("Kafka issue source: consumes a topic.", after)
        self.assertIn("`SOURCE_NAMES`", before)
        self.assertNotIn("`KafkaSource`", before)

    def test_deleting_a_module_leaves_no_dead_link(self):
        """Acceptance 2: the regenerated map links only to files that exist."""
        self.build()
        self.assertTrue(am.check_links(self.build(), self.output.parent) == [])
        (self.root / "sources" / "obsidian.py").unlink()
        fresh = self.build()
        self.assertNotIn("obsidian", fresh)
        self.assertEqual(am.check_links(fresh, self.output.parent), [])
        self.assertEqual(am.check_links(self.build(), self.output.parent), [])

    def test_the_old_map_after_a_deletion_is_stale_not_silently_kept(self):
        """A map that still links a deleted module must fail ``--check``."""
        stale = self.build()
        (self.root / "sources" / "obsidian.py").unlink()
        dead = am.check_links(stale, self.output.parent)
        self.assertTrue(any("obsidian" in link for link in dead), dead)
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text(stale, encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = am.main(["--check", "--root", str(self.root),
                          "--output", str(self.output)])
        self.assertEqual(rc, 1)
        self.assertIn("过期", err.getvalue())

    def test_check_passes_on_a_fresh_map_and_fails_after_an_edit(self):
        self.assertEqual(am.main(["--root", str(self.root),
                                  "--output", str(self.output)]), 0)
        self.assertEqual(am.main(["--check", "--root", str(self.root),
                                  "--output", str(self.output)]), 0)
        _write(self.root / "core.py", '"""A different summary."""\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = am.main(["--check", "--root", str(self.root),
                          "--output", str(self.output)])
        self.assertEqual(rc, 1)

    def test_public_symbols_follow_all_and_exclude_private_names(self):
        rows = {m.name: m for m in am.scan(self.root)}
        core = rows["super_agent.core"]
        self.assertEqual(core.public, ["Round", "run"])
        self.assertNotIn("_hidden", core.public)
        self.assertNotIn("_CACHE", core.public)
        self.assertEqual(rows["super_agent.sources.obsidian"].public,
                         ["ObsidianSource", "SOURCE_NAMES", "build"])

    def test_importers_are_the_modules_that_really_import_it(self):
        who = am.importers(am.scan(self.root))
        self.assertEqual(who["super_agent.sources.obsidian"], ["super_agent.core"])
        self.assertEqual(who["super_agent.sources"], ["super_agent.core"])
        self.assertEqual(who["super_agent.core"], [])

    def test_platform_pairs_show_a_missing_counterpart(self):
        (self.root / "platform_parts" / "linux" / "procs.py").write_text(
            '"""Process probe."""\n', encoding="utf-8")
        text = self.build()
        self.assertIn("`procs.py` | 有 | **缺**", text)

    def test_a_skip_list_is_not_reported_as_a_plugin_registry(self):
        """``EXCLUDED_NAMES`` ends in NAMES but its keys are file names."""
        _write(self.root / "core.py", '''
            """Round orchestration for the fixture."""

            EXCLUDED_NAMES = {"engine.pid": "live_claim"}
            BACKEND_NAMES = {"kimi": object}
            ''')
        text = self.build()
        registry_section = text.split("### 注册表", 1)[1].split("###", 1)[0]
        self.assertNotIn("EXCLUDED_NAMES", registry_section)
        self.assertIn("`BACKEND_NAMES`", registry_section)
        self.assertIn("`kimi`", registry_section)

    def test_the_summary_is_the_first_docstring_line(self):
        rows = {m.name: m for m in am.scan(self.root)}
        self.assertEqual(rows["super_agent"].summary, "Fixture engine package.")
        self.assertEqual(rows["super_agent.core"].summary,
                         "Round orchestration for the fixture.")

    def test_an_unparsable_module_is_reported_not_dropped(self):
        _write(self.root / "broken.py", "def oops(:\n")
        rows = {m.name: m for m in am.scan(self.root)}
        self.assertIn("super_agent.broken", rows)
        self.assertTrue(rows["super_agent.broken"].error)


class TheRealMap(unittest.TestCase):
    """The committed map must match the tree it claims to describe."""

    def test_the_map_file_is_tracked_and_current(self):
        output = ROOT / "docs" / "architecture" / "module_map.md"
        self.assertTrue(output.is_file(), "缺 docs/architecture/module_map.md")
        expected = am.build_map(ROOT / "super_agent", output)
        self.assertEqual(output.read_text(encoding="utf-8"), expected,
                         "地图过期：运行 python tools/architecture_map.py")

    def test_the_real_map_has_no_dead_links(self):
        output = ROOT / "docs" / "architecture" / "module_map.md"
        text = output.read_text(encoding="utf-8")
        self.assertEqual(am.check_links(text, output.parent), [])


class ReadmeIsThin(unittest.TestCase):
    """README keeps the five entrances and links out; details live in the map."""

    def setUp(self) -> None:
        self.text = (ROOT / "docs" / "architecture" / "README.md").read_text(
            encoding="utf-8")

    def test_it_links_the_generated_map_and_the_three_deep_pages(self):
        for target in ("module_map.md", "platforms.md", "datasources.md",
                       "runtimes.md", "future_sources.md"):
            with self.subTest(target=target):
                self.assertIn(target, self.text)

    def test_it_names_the_five_entrances(self):
        for name in ("launcher", "Engine", "Store", "ProjectSpec",
                     "datasource", "runtime", "platform"):
            with self.subTest(name=name):
                self.assertIn(name, self.text)

    def test_no_measured_counts(self):
        """Numbers that go stale belong to the generated map, not this page."""
        for pattern in ("个模块", "个导入方", "实测", "调用点"):
            with self.subTest(pattern=pattern):
                self.assertNotIn(pattern, self.text)

    def test_its_links_resolve(self):
        base = ROOT / "docs" / "architecture"
        self.assertEqual(am.check_links(self.text, base), [])


if __name__ == "__main__":
    unittest.main()
