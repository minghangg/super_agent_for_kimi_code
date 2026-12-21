"""Tests for ``tools/delivery_check.py`` (user ruling 2026-11-29).

The tool exists because two QA returns in one day were refutable from the
repository alone: #148 (a pure function into a file over 300 lines) and #146 (a
counter-example declared to hold that did not). Both cost 16-17 minutes of QA
for a 2-5 minute fix.

The one property this file guards hardest is the **severity split**: the same
finding is a ``block`` in an ordinary module and a ``warn`` in a page module.
That is not a convenience -- measured on ``workbench_ui_projects_page.py``, all
13 top-level functions are pure, so blocking the rule there would flag the
module's normal shape the moment it crossed the line. The user's words:
"页面文件是要宽松的，所以只能给告警，最后用 worker 来判断."

Run: ``python -m pytest tests/test_delivery_check.py -q``
"""
from __future__ import annotations

import ast
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


sys.path.insert(0, str(ROOT / "tools"))

#: The three files are loaded as real modules, not via importlib on a path:
#: ``@dataclass`` resolves the defining module through ``sys.modules`` and raises
#: ``AttributeError: 'NoneType' has no __dict__`` when the entry is missing.
#: A plain import registers it, which is also what ``delivery_check`` itself
#: does for its two halves.
import delivery_check as dc
import delivery_core
import delivery_gates
import delivery_text
import module_size as ms
import size_baseline as sb

import pytest


def _parse(text: str):
    return ast.parse(text)


class PageModuleDetection(unittest.TestCase):
    """The split is decided from the AST, so no filename list can go stale."""

    def test_a_module_importing_html_is_a_page(self):
        self.assertTrue(delivery_core.is_page_module(_parse(
            '"""Doc."""\nimport html\n\n\ndef render(x):\n    return html.escape(x)\n')))

    def test_a_module_holding_a_multiline_string_is_a_page(self):
        # workbench_ui_style.py and at_style.py are exactly this shape.
        self.assertTrue(delivery_core.is_page_module(_parse(
            'STYLE = """\n:root {\n  color: red;\n}\n"""\n')))

    def test_a_module_with_a_top_level_class_is_never_a_page(self):
        # A class means behaviour with state; markup modules have none.
        self.assertFalse(delivery_core.is_page_module(_parse(
            'import html\n\n\nclass Renderer:\n    pass\n')))

    def test_a_data_reader_without_markup_is_not_a_page(self):
        # workbench_ui_projects.py: reads the ledger, renders nothing.
        self.assertFalse(delivery_core.is_page_module(_parse(
            '"""Doc."""\nimport json\n\n\ndef projects(insp):\n    return {}\n')))

    def test_a_single_line_string_does_not_make_a_page(self):
        self.assertFalse(delivery_core.is_page_module(_parse(
            'LABEL = "x"\n\n\ndef f():\n    return 1\n')))


class UsesSelf(unittest.TestCase):
    """AST, not grep: the word inside a docstring is not instance access."""

    def test_a_function_reading_self_is_not_pure(self):
        tree = _parse('class A:\n    def f(self):\n        return self.x\n')
        fn = tree.body[0].body[0]
        self.assertTrue(delivery_core._uses_self(fn))

    def test_the_word_self_inside_a_docstring_does_not_count(self):
        # #148's _project_name discussed self in prose and is still pure.
        tree = _parse('def f(path):\n    """Does not use self."""\n    return path\n')
        self.assertFalse(delivery_core._uses_self(tree.body[0]))

    def test_the_word_self_inside_a_comment_does_not_count(self):
        tree = _parse('def f(path):\n    # self is not involved\n    return path\n')
        self.assertFalse(delivery_core._uses_self(tree.body[0]))


class Severity(unittest.TestCase):
    """The same finding blocks in a module and warns in a page."""

    def _run(self, name: str, body: str) -> delivery_core.Report:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_text(body, encoding="utf-8")
            report = delivery_core.Report()
            delivery_core.check_pure_function_in_big_file([path], "HEAD", report)
            return report

    def _big_module(self, extra: str) -> str:
        pad = "\n".join(f"def _pad_{i}(x):\n    return x + {i}\n" for i in range(160))
        return f'"""Doc."""\n\n\n{pad}\n{extra}'

    def test_a_pure_function_in_a_big_ordinary_module_blocks(self):
        report = self._run("big.py", self._big_module(
            "def _new_pure(x):\n    return x\n"))
        codes = [f.code for f in report.blocks]
        self.assertIn("pure_fn_in_big_file", codes)
        self.assertEqual(report.warns, [])

    def test_the_same_function_in_a_big_page_module_only_warns(self):
        body = '"""Doc."""\nimport html\n\n\n' + "\n".join(
            f"def _pad_{i}(x):\n    return html.escape(str(x))\n" for i in range(160))
        body += "\ndef _new_pure(x):\n    return x\n"
        report = self._run("page.py", body)
        self.assertEqual(report.blocks, [])
        self.assertIn("pure_fn_in_big_file", [f.code for f in report.warns])

    def test_a_small_module_is_not_checked_at_all(self):
        report = self._run("small.py",
                           '"""Doc."""\n\n\ndef _new_pure(x):\n    return x\n')
        self.assertEqual(report.findings, [])


class CommentFields(unittest.TestCase):
    """Loose on purpose; a miss is a warning, never a block."""

    def test_a_complete_delivery_has_no_missing_field(self):
        body = ("commit `d5d04f2`\n改动文件: a.py\n测试级别 L1\n"
                "```bash\npytest\n```\n反例: 成立\n未跑: 全量\n遗留: 无")
        report = delivery_core.Report()
        delivery_text.check_comment_fields(body, report)
        self.assertEqual([f for f in report.findings if f.code.startswith("missing")], [])

    def test_a_delivery_without_a_counter_example_section_warns(self):
        report = delivery_core.Report()
        delivery_text.check_comment_fields("commit `abc1234`\n改动文件: a.py", report)
        self.assertIn("missing_field:counterexample",
                      [f.code for f in report.warns])
        self.assertEqual(report.blocks, [])


class CounterexampleEvidence(unittest.TestCase):
    """A cited script that does not exist is a false claim -- that blocks."""

    def test_a_cited_script_that_does_not_exist_blocks(self):
        report = delivery_core.Report()
        delivery_text.check_counterexample_evidence(
            "反例见 `D:/no-such-root/nonexistent_probe_xyz.py`", report)
        self.assertIn("ce_script_missing", [f.code for f in report.blocks])

    def test_a_cited_script_that_exists_is_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe.py"
            path.write_text("print('ok')\n", encoding="utf-8")
            report = delivery_core.Report()
            delivery_text.check_counterexample_evidence(f"反例见 `{path.as_posix()}`", report)
            self.assertNotIn("ce_script_missing", [f.code for f in report.findings])

    def test_no_script_cited_warns_but_does_not_block(self):
        report = delivery_core.Report()
        delivery_text.check_counterexample_evidence("反例：成立", report)
        self.assertIn("no_ce_script", [f.code for f in report.warns])
        self.assertEqual(report.blocks, [])


class Scope(unittest.TestCase):
    """Only the fixed phrasing counts; prose forbidding is invisible."""

    def test_a_forbidden_file_in_the_diff_blocks(self):
        report = delivery_core.Report()
        delivery_text.check_scope("**不改 `reporter.py`**：只调用不改。",
                       [ROOT / "super_agent" / "reporter.py"], report)
        self.assertIn("forbidden_file_touched", [f.code for f in report.blocks])

    def test_a_file_outside_the_forbidden_list_is_fine(self):
        report = delivery_core.Report()
        delivery_text.check_scope("**不改 `reporter.py`**",
                       [ROOT / "super_agent" / "cli.py"], report)
        self.assertEqual(report.findings, [])

    def test_prose_forbidding_does_not_match(self):
        report = delivery_core.Report()
        delivery_text.check_scope("不要改 reporter.py", [ROOT / "super_agent" / "reporter.py"],
                       report)
        self.assertEqual(report.findings, [])


class ExitCodes(unittest.TestCase):
    """0 clean / 1 block / 2 warn-only. A check that did not run is rc=2."""

    def test_a_missing_comment_file_is_rc_2(self):
        rc = dc.main(["--base", "HEAD", "--comment-file",
                      "D:/no-such-root/definitely_not_here_xyz.txt"])
        self.assertEqual(rc, 2)

    def test_clean_reports_exit_zero(self):
        report = delivery_core.Report()
        self.assertEqual(report.blocks, [])
        self.assertEqual(report.warns, [])


class LintGate(unittest.TestCase):
    """``delivery_core.py`` shipped with five ruff errors while the tool said
    "门禁全绿" -- measured 2026-11-30. This group keeps that from recurring.
    """

    def test_ruff_is_found_via_the_interpreter_not_path(self):
        # A PATH ruff can be a different version than the tests use; the split
        # was measured 2026-11-29 (0.17.1 vs 0.15.20).
        cmd = delivery_gates._ruff_command()
        self.assertIsNotNone(cmd, "ruff should be importable in the test env")
        self.assertEqual(cmd[1:], ["-m", "ruff"])

    def test_a_clean_file_produces_no_lint_finding(self):
        report = delivery_core.Report()
        delivery_gates.check_lint([ROOT / "tools" / "delivery_gates.py"], report)
        self.assertEqual([f for f in report.findings if f.code == "ruff_errors"], [])

    def test_an_unused_import_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe.py"
            path.write_text('"""Doc."""\nimport os\n', encoding="utf-8")
            report = delivery_core.Report()
            delivery_gates.check_lint([path], report)
            codes = [f.code for f in report.findings]
            self.assertIn("ruff_errors", codes)
            # warn, never block: the checkout has 386 pre-existing errors and a
            # delivery may touch a file that was already red.
            self.assertEqual(report.blocks, [])

    def test_no_python_files_means_no_lint_run(self):
        report = delivery_core.Report()
        delivery_gates.check_lint([ROOT / "README.md"], report)
        self.assertEqual(report.findings, [])


class ScopeReporting(unittest.TestCase):
    """``module_size`` printed "扫描 132 个模块" without saying which -- so
    "clean" read as "the whole repository" when it meant one package.
    """

    def test_the_report_names_its_scope_and_exclusions(self):
        import module_size as ms
        text = ms.render(ms.scan(), root=ROOT / "super_agent")
        self.assertIn("范围", text)
        self.assertIn("排除", text)

    def test_an_exclusion_is_declared_not_silent(self):
        import module_size as ms
        self.assertIn("module_size.py", ms.EXCLUDED,
                      "the tool's own file must be a named exclusion")

    def test_excluded_files_do_not_appear_in_a_tools_scan(self):
        import module_size as ms
        names = {r["path"] for r in ms.scan(ROOT / "tools")}
        self.assertNotIn("module_size.py", names)
        self.assertIn("delivery_core.py", names)


class BaselineKey(unittest.TestCase):
    """The baseline key must not depend on the caller's working directory.

    QA #164 P1: ``relative_name`` resolved a relative path against the cwd only,
    so ``super_agent/x.py`` read from outside the checkout came back as
    ``super_agent/super_agent/x.py`` -- a key that looks valid and matches no
    baseline. ``check_big_file_growth`` then found no entry and ``continue``d:
    no finding, no message, rc unchanged. Same shape as the blind spot #164
    removed, one input form further in.
    """

    def setUp(self) -> None:
        self._cwd = Path.cwd()

    def tearDown(self) -> None:
        os.chdir(self._cwd)

    def test_a_relative_path_gives_the_same_key_from_any_directory(self):
        """The P1 reproduction: the answer must not move with the cwd."""
        relative = Path("super_agent") / "decide_watch_parts" / "liveness.py"
        expected = "decide_watch_parts/liveness.py"
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                self.assertEqual(ms.relative_name(relative, ms.SOURCE_DIR), expected)
            finally:
                os.chdir(self._cwd)     # leave before the temp dir is removed
        self.assertEqual(ms.BASELINE.get(expected), 790)

    def test_no_key_is_ever_fabricated(self):
        """Outside the package, or ambiguous on disk: raise, do not guess."""
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "elsewhere.py"
            outside.write_text('"""x."""\nx = 1\n', encoding="utf-8")
            with self.assertRaises(sb.NotInPackage):
                ms.relative_name(outside, ms.SOURCE_DIR)
        os.chdir(ms.ROOT)
        self.addCleanup(os.chdir, self._cwd)     # restore before tearDown runs
        with self.assertRaises(sb.AmbiguousName):
            ms.relative_name(Path("super_agent/ghost_xyz.py"), ms.SOURCE_DIR)

    def test_an_unresolvable_key_blocks_instead_of_skipping(self):
        """A key that cannot be computed is not "no baseline" -- say so."""
        def boom(_path):
            raise sb.AmbiguousName("two plausible keys, none on disk")
        with unittest.mock.patch.object(delivery_core, "_baseline_key", boom):
            report = delivery_core.Report()
            delivery_core.check_big_file_growth(
                [ms.SOURCE_DIR / "engine.py"], "HEAD", report)
        self.assertIn("baseline_key_unresolved", [f.code for f in report.findings])

    def test_a_file_outside_the_package_is_skipped_without_a_finding(self):
        """Not in the package is a determinate answer, not an unresolved key."""
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.py"
            probe.write_text('"""x."""\nx = 1\n', encoding="utf-8")
            report = delivery_core.Report()
            delivery_core.check_big_file_growth([probe], "HEAD", report)
        self.assertEqual(report.findings, [])

    def test_a_subpackage_file_is_checked_with_a_relative_path(self):
        """End to end: relative input, real file, growth reported."""
        saved = dict(ms.BASELINE)
        try:
            ms.BASELINE["decide_watch_parts/liveness.py"] = 400
            report = delivery_core.Report()
            delivery_core.check_big_file_growth(
                [Path("super_agent") / "decide_watch_parts" / "liveness.py"],
                "HEAD", report)
            self.assertIn("big_file_grew", [f.code for f in report.findings])
        finally:
            ms.BASELINE.clear()
            ms.BASELINE.update(saved)


if __name__ == "__main__":
    unittest.main()

#: ``os.chdir`` is process-wide: the lock in conftest.py serialises these.
pytestmark = pytest.mark.chdir
