"""Tests for ``tools/module_size.py`` (user ruling 2026-11-25).

The tool exists because a size rule with no measurement is a wish: the
repository's ``engine.py`` grew from 599 to 5787 lines over 76 commits, none of
which added 5000 lines. Each one added a few dozen.

Two properties carry the design, and each is a counter-example rather than a
happy path:

* **growth fails, history reports.** A check that fails on the 13 files that are
  already over 750 lines can never pass, and a check that can never pass gets
  switched off -- which is how #109's six permanently-red selfchecks happened.
  So an unchanged large file must be reported and still exit 0, while a file
  that grew past its baseline must exit 1.
* **a scan that did not run must not look clean.** Unreadable or unparsable
  input exits 2, never 0.

Run: ``python -m pytest tests/test_module_size.py -q``
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("module_size", ROOT / "tools" / "module_size.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ms = _load()


class Growth(unittest.TestCase):
    """Historical debt never fails; new debt and large growth do.

    The rule (user ruling 2026-11-25): a file that was already over the line is
    never a failure for being big, because blocking it stops work on exactly the
    code that needs work. ``worker.md`` §3.1.1 puts it the other way round:
    refusing to edit a large file is a P0, since that makes the debt permanent.
    """

    def setUp(self) -> None:
        self._saved = dict(ms.BASELINE)

    def tearDown(self) -> None:
        ms.BASELINE.clear()
        ms.BASELINE.update(self._saved)

    def row(self, name: str, lines: int) -> dict:
        return {"path": name, "lines": lines, "docstring": True,
                "functions": 1, "long_functions": []}

    def test_an_unchanged_large_file_is_not_a_failure(self):
        ms.BASELINE["big.py"] = 900
        self.assertEqual(ms.over_budget([self.row("big.py", 900)]), [])

    def test_a_large_file_may_be_edited_without_going_red(self):
        """The whole point: ordinary edits to historical debt must pass."""
        ms.BASELINE["big.py"] = 900
        for lines in (905, 920, 900 + ms.GROWTH_ALLOWANCE):
            with self.subTest(lines=lines):
                self.assertEqual(ms.over_budget([self.row("big.py", lines)]), [])

    def test_a_large_file_growing_past_the_allowance_fails(self):
        ms.BASELINE["big.py"] = 900
        over = ms.over_budget([self.row("big.py", 900 + ms.GROWTH_ALLOWANCE + 1)])
        self.assertEqual(len(over), 1)
        self.assertIn("grew", over[0]["reason"])

    def test_a_new_large_file_fails(self):
        ms.BASELINE.pop("new.py", None)
        over = ms.over_budget([self.row("new.py", ms.FILE_ALARM + 1)])
        self.assertEqual(len(over), 1)
        self.assertIn("new file", over[0]["reason"])

    def test_a_small_new_file_passes(self):
        ms.BASELINE.pop("small.py", None)
        self.assertEqual(ms.over_budget([self.row("small.py", 100)]), [])

    def test_a_file_that_was_under_the_line_and_crossed_it_fails(self):
        """The one case that is a genuine new problem."""
        ms.BASELINE.pop("tiny.py", None)
        self.assertEqual(ms.over_budget([self.row("tiny.py", ms.FILE_ALARM)]), [])
        self.assertEqual(len(ms.over_budget([self.row("tiny.py", ms.FILE_ALARM + 1)])), 1)

    def test_a_shrunk_file_is_never_a_failure_and_is_marked_cleaned(self):
        ms.BASELINE["big.py"] = 900
        self.assertEqual(ms.over_budget([self.row("big.py", 700)]), [])
        status = ms.cleanup_status([self.row("big.py", 700)])
        self.assertTrue(status[0]["cleaned"])
        self.assertEqual(status[0]["delta"], -200)


class Scanning(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_missing_docstring_is_reported(self):
        self.write("nodoc.py", "x = 1\n")
        rows = ms.scan(self.root)
        self.assertEqual(ms.missing_docstrings(rows), ["nodoc.py"])

    def test_a_present_docstring_is_not_reported(self):
        self.write("ok.py", '"""What this module is for."""\nx = 1\n')
        self.assertEqual(ms.missing_docstrings(ms.scan(self.root)), [])

    def test_a_long_function_is_counted(self):
        body = "\n".join(f"    x{i} = {i}" for i in range(60))
        self.write("long.py", f'"""doc."""\n\ndef f():\n{body}\n')
        rows = ms.scan(self.root)
        self.assertEqual(len(rows[0]["long_functions"]), 1)
        self.assertGreater(rows[0]["long_functions"][0]["lines"], ms.FUNC_ALARM)

    def test_an_unparsable_file_is_an_error_not_a_clean_pass(self):
        self.write("broken.py", "def f(:\n")
        rows = ms.scan(self.root)
        self.assertIn("error", rows[0])
        self.assertEqual(ms.main([], root=self.root), 2)

    def test_an_empty_directory_exits_two(self):
        """A scan that found nothing must not report success."""
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            rc = ms.main([], root=self.root)
        self.assertEqual(rc, 2)
        self.assertIn("扫不到", buf.getvalue())

    def test_subdirectory_modules_are_scanned(self):
        """#164: splitting a big file into a subpackage must not hide it."""
        sub = self.root / "parts"
        sub.mkdir()
        (sub / "deep.py").write_text('"""doc."""\nx = 1\n', encoding="utf-8")
        rows = ms.scan(self.root)
        self.assertEqual([r["path"] for r in rows], ["parts/deep.py"])

    def test_two_files_sharing_a_basename_stay_distinct(self):
        """Seven ``__init__.py`` and two ``components.py`` exist: names collide.

        A key of ``path.name`` would collapse them into one row and attach one
        file's baseline to the other, which is a silent wrong answer rather than
        an error. The key is the path below the root.
        """
        for where in ("a", "b"):
            (self.root / where).mkdir()
            (self.root / where / "components.py").write_text(
                f'"""doc {where}."""\nx = "{where}"\n', encoding="utf-8")
        rows = ms.scan(self.root)
        self.assertEqual([r["path"] for r in rows],
                         ["a/components.py", "b/components.py"])

    def test_an_excluded_name_is_excluded_wherever_it_lives(self):
        sub = self.root / "parts"
        sub.mkdir()
        excluded = next(iter(ms.EXCLUDED))
        (sub / excluded).write_text('"""doc."""\nx = 1\n', encoding="utf-8")
        (sub / "kept.py").write_text('"""doc."""\nx = 1\n', encoding="utf-8")
        self.assertEqual([r["path"] for r in ms.scan(self.root)], ["parts/kept.py"])


class RealRepository(unittest.TestCase):
    """The shipped tree must not be over its own recorded baselines."""

    def test_no_file_has_grown_past_its_baseline(self):
        rows = ms.scan()
        self.assertTrue(rows, "scan found no modules")
        self.assertEqual(ms.over_budget(rows), [])

    def test_every_recorded_baseline_names_a_real_file(self):
        names = {r["path"] for r in ms.scan()}
        for name in ms.BASELINE:
            self.assertIn(name, names, f"baseline names a file that is gone: {name}")

    def test_at_most_one_module_lacks_a_docstring(self):
        """Pinned as a count so a new undocumented module fails the test."""
        missing = ms.missing_docstrings(ms.scan())
        self.assertLessEqual(len(missing), 1, missing)


class CodeLines(unittest.TestCase):
    """Code-line counting: what the second column is for.

    Physical lines alone rewarded two things that are not "a smaller file":
    deleting logic and writing prose in its place (number flat, content gone),
    and compressing twenty explanatory lines into one unreadable line (number
    down, readability worse). Both are invisible to ``wc -l`` and both are
    visible here.
    """

    def test_blanks_and_comment_only_lines_are_free(self):
        text = "a = 1\n\n# a note\n   # indented note\nb = 2\n"
        self.assertEqual(ms.code_lines(text), 2)

    def test_a_trailing_comment_still_counts_as_code(self):
        # "x = 1  # why" is a line someone has to read; it is not free.
        self.assertEqual(ms.code_lines("x = 1  # why\n"), 1)

    def test_a_docstring_counts_as_code(self):
        self.assertEqual(ms.code_lines('"""Module."""\n'), 1)

    def test_swapping_logic_for_comments_lowers_the_count(self):
        """The trick this column exists to catch: same physical size, less code."""
        before = "a = 1\nb = 2\nc = 3\n"
        after = "# a = 1\n# b = 2\n# c = 3\n"
        self.assertEqual(len(before.splitlines()), len(after.splitlines()))
        self.assertEqual(ms.code_lines(after), 0)
        self.assertLess(ms.code_lines(after), ms.code_lines(before))

    def test_a_file_whose_code_grew_past_its_code_baseline_fails(self):
        row = {"path": "engine.py", "lines": 100, "code_lines": 10_000}
        base = ms.CODE_BASELINE["engine.py"]
        self.assertGreater(row["code_lines"], base + ms.GROWTH_ALLOWANCE)
        reasons = [r["reason"] for r in ms.over_budget([row])]
        self.assertTrue(any("code lines grew" in r for r in reasons), reasons)

    def test_every_code_baseline_names_a_real_file(self):
        names = {r["path"] for r in ms.scan()}
        for name in ms.CODE_BASELINE:
            self.assertIn(name, names, f"code baseline names a gone file: {name}")

    def test_every_code_baseline_has_a_physical_baseline(self):
        """Two tables must cover the same files, or one column silently skips."""
        self.assertEqual(set(ms.CODE_BASELINE), set(ms.BASELINE))


class LogicLines(unittest.TestCase):
    """Markup is data, not logic (user ruling 2026-11-29).

    The counter-example that forced this column: ``workbench_ui_style.py`` is one
    CSS string and nothing else. ``code_lines`` calls it 203 lines of code, and the
    only ways to satisfy that count are deleting the stylesheet or squashing it
    onto fewer lines -- both make the file worse. The page modules have the same
    shape at a smaller scale (287 physical, 187 logic for ``workbench_ui_page``).

    Each test below is a way the measurement could be wrong rather than a happy
    path: single-line strings must still count (a line that also runs code is a
    line someone reads), docstrings must not be double-counted as templates, and
    an unparsable file must never look exempt.
    """

    def test_a_multiline_string_constant_is_not_logic(self):
        text = 'STYLE = """\n:root {\n  color: red;\n}\n"""\nx = 1\n'
        tree = ast.parse(text)
        self.assertEqual(ms.code_lines(text), 6)
        self.assertEqual(ms.logic_lines(text, tree), 2)   # the assignment + x = 1

    def test_a_single_line_string_still_counts(self):
        # "x = 'a'" runs code on the line; it is not a document.
        text = "x = 'a'\ny = 'b'\n"
        self.assertEqual(ms.logic_lines(text, ast.parse(text)), 2)

    def test_a_docstring_is_not_double_counted_as_a_template(self):
        text = '"""Module doc.\n\nMore prose.\n"""\nx = 1\n'
        tree = ast.parse(text)
        # Both columns charge the docstring: it is content someone reads.
        self.assertEqual(ms.code_lines(text), 4)
        self.assertEqual(ms.logic_lines(text, tree), 4)

    def test_an_unparsable_file_is_never_exempt(self):
        text = "def broken(:\n  pass\n"
        self.assertEqual(ms.logic_lines(text, None), ms.code_lines(text))

    def test_the_stylesheet_module_reports_near_zero_logic(self):
        """The real file, not a fixture: this is the case that started it."""
        row = next(r for r in ms.scan() if r["path"] == "workbench_ui_style.py")
        self.assertGreater(row["code_lines"], 100)
        self.assertLess(row["logic_lines"], 20, row)

    def test_over_target_is_reported_but_never_fails_for_recorded_debt(self):
        """300 is a target for files already on the books (worker.md §3.1.1)."""
        ms.BASELINE["x.py"] = 400
        try:
            row = {"path": "x.py", "lines": 400, "code_lines": 400, "logic_lines": 400}
            self.assertEqual([r["path"] for r in ms.over_target([row])], ["x.py"])
            # The gate is over_budget; a target-only violation must not appear there.
            self.assertEqual(ms.over_budget([row]), [])
        finally:
            ms.BASELINE.pop("x.py", None)

    def test_a_new_file_over_the_target_fails(self):
        """#164 hard criterion 3: a 400-logic-line new module must be refused.

        Before #164 only physical size at the 750 alarm line failed a new file,
        so a 400-logic-line module added inside a subpackage passed both the
        scan and the gate -- the same blind spot, one layer down.
        """
        row = {"path": "sub/new.py", "lines": 400, "code_lines": 400,
               "logic_lines": 400}
        reasons = [r["reason"] for r in ms.over_budget([row])]
        self.assertTrue(any("300 logic" in r for r in reasons), reasons)

    def test_a_new_file_under_the_target_passes(self):
        row = {"path": "sub/small.py", "lines": 200, "code_lines": 200,
               "logic_lines": 200}
        self.assertEqual(ms.over_budget([row]), [])

    def test_page_modules_are_under_the_target_after_the_exemption(self):
        """A page module must be judged on what it runs, or it can never comply."""
        rows = {r["path"]: r for r in ms.scan()}
        for name in ("workbench_ui_page.py", "workbench_ui_projects_page.py"):
            self.assertLessEqual(rows[name]["logic_lines"], ms.LOGIC_TARGET, name)

    def test_every_row_carries_a_logic_count(self):
        """A column missing on some rows would silently skip them in the report."""
        for row in ms.scan():
            self.assertIn("logic_lines", row, row.get("path"))


if __name__ == "__main__":
    unittest.main()