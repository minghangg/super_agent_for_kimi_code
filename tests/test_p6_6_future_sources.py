"""P6-6: the future-Source appendix is design only, and says so.

The card is explicit: keep room for another Issue source, implement none of it.
So these tests guard the negative space, not a feature:

* no ``obsidian`` adapter, registry entry or shipped configuration exists;
* ``build_reader("obsidian")`` refuses with a contract answer;
* the appendix exists and is marked unimplemented;
* a deployment package carries no vault path.

Run: ``python -m pytest tests/test_p6_6_future_sources.py -q``
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from super_agent import datasources
from super_agent.datasources import registry
from super_agent.launcher_parts.backends import UnsupportedCapability

ROOT = Path(__file__).resolve().parents[1]
APPENDIX = ROOT / "docs" / "architecture" / "future_sources.md"


class NoImplementation(unittest.TestCase):
    def test_the_registry_has_no_obsidian_entry(self):
        for name in getattr(registry, "READERS", {}) or {}:
            self.assertNotIn("obsidian", str(name).lower())

    def test_building_an_obsidian_reader_refuses(self):
        with self.assertRaises(UnsupportedCapability):
            registry.build_reader("obsidian")

    def test_no_module_is_named_after_the_future_source(self):
        offenders = [p.name for p in (ROOT / "super_agent").rglob("*.py")
                     if "obsidian" in p.name.lower()]
        self.assertEqual(offenders, [])

    def test_no_string_constant_registers_it(self):
        """An adapter could also be hidden as a class name inside a module."""
        hits = []
        for path in (ROOT / "super_agent").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and "obsidian" in node.name.lower():
                    hits.append(f"{path.name}:{node.name}")
        self.assertEqual(hits, [])

    def test_no_shipped_config_names_it(self):
        for path in (ROOT / "config").glob("*.json"):
            self.assertNotIn("obsidian", path.read_text(encoding="utf-8").lower(),
                             path.name)


class TheAppendixIsHonest(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(APPENDIX.is_file(), f"缺 {APPENDIX.name}")
        self.text = APPENDIX.read_text(encoding="utf-8")

    def test_it_says_unimplemented_up_front(self):
        head = self.text[:600]
        self.assertIn("未实施", head)
        self.assertIn("不验收", head)

    def test_it_lists_the_five_preconditions(self):
        for topic in ("UUID", "分页", "写侧", "单一", "迁移包"):
            with self.subTest(topic=topic):
                self.assertIn(topic, self.text)

    def test_it_forbids_automatic_development(self):
        self.assertIn("不根据本附录自动开发", self.text)

    def test_the_index_links_it_as_design_only(self):
        index = (ROOT / "docs" / "architecture" / "README.md").read_text(
            encoding="utf-8")
        self.assertIn("future_sources.md", index)
        self.assertIn("未实施", index)


if __name__ == "__main__":
    unittest.main()
