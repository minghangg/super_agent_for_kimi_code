"""Pre-delivery check: does the delivery's own claim match the repository?

Why this exists (user ruling 2026-11-29)
----------------------------------------
Two QA returns in one day were both machine-detectable before delivery:

* **#148** -- a new pure function written into a file already over 300 lines.
  QA spent 17 minutes to find it; the fix took 2 minutes.
* **#146** -- a counter-example declared "holds" that did not hold. QA spent
  16 minutes; the fix took 5.

Both are *claims about the repository that the repository can refute*. This tool
refutes them in about a second, before the comment is posted.

What this is not
----------------
Not a test runner and not a replacement for QA. It is static: it cannot tell you
whether the code is *correct*, only whether the delivery contradicts a fact that
is already on disk. Section "what it cannot see" in the docstring of each check
says which QA duty it does not cover.

Severity is a **decision, not a discovery** (user ruling 2026-11-29)
--------------------------------------------------------------------
"页面文件是要宽松的，所以只能给告警，最后用 worker 来判断."

A page module is mostly markup, and *every* function in it is pure -- measured on
``workbench_ui_projects.py``: 13 top-level functions, all ``uses_self=False``. So
the rule "a new pure function must not land in a file over 300 lines" would flag
all 13 the moment the file crossed 300, which is not a defect but the normal
shape of a page. The same check therefore reports:

* ``block`` in an ordinary module -- the #148 defect;
* ``warn`` in a page module -- the worker decides and says why in the delivery.

The module kind is decided from the AST, not the filename: a module with no
top-level class that either imports :mod:`html` or defines a module-level
multi-line string constant is a page module. ``workbench_ui_style.py`` (one
assignment, 198 lines of CSS) and ``at_style.py`` both qualify without a list to
maintain.

Exit codes
----------
``0`` nothing to report; ``1`` at least one ``block``; ``2`` no block but at
least one ``warn``. ``2`` is not a failure: it is "read these before posting".

Usage::

    python tools/delivery_check.py --issue 149 --base HEAD~1
    python tools/delivery_check.py --issue 149 --base HEAD~1 \\
        --comment-file D:/temp_safkc/iss149_delivery.md
    python tools/delivery_check.py --json
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import module_size as ms
import size_baseline as sb

#: A new file this large is not "slightly over": the rule is about not adding a
#: second big file beside the first.
PAGE_IMPORTS = frozenset({"html"})

#: The seven fields a delivery comment carries (``worker.md`` §4). Loose on
#: purpose: the templates in use are habits, not a fixed shape, so a strict
#: regex would report "missing" for a delivery that has the content under a
#: different heading. Everything here is a ``warn``.
REQUIRED_FIELDS = {
    "commit": r"commit\s*[:：]?\s*`?[0-9a-f]{7,40}",
    "files": r"改动文件|改了什么|交付了什么|文件",
    "test_level": r"\bL[0-3]\b|测试级别",
    "commands": r"```|\$ |命令",
    "counterexample": r"反例",
    "not_run": r"未跑|未执行|未覆盖|没跑",
    "leftover": r"遗留|未完成|TODO|下一步",
}

#: A counter-example script older than this is "probably not re-run". One hour
#: is the span of a single delivery; a script from yesterday proves nothing.
CE_SCRIPT_MAX_AGE_S = 3600.0

#: Where a delivery is expected to put a counter-example script.
CE_SCRIPT_PATTERN = re.compile(r"`([A-Za-z]:/[^\s`]+\.py)`")


def _rel(path: Path) -> str:
    """Path relative to the checkout, or the absolute path when it is outside.

    A file outside the checkout still has to be nameable: the test suite hands
    in temp directories, and ``relative_to`` raises on those rather than
    returning something wrong -- which is the behaviour to keep, not to catch.
    """
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _baseline_key(path: Path) -> str:
    """The name :mod:`module_size` records a file under.

    A bare ``path.name`` was right while the scan was non-recursive. Since #164
    subpackage modules are measured too, and two ``components.py`` plus seven
    ``__init__.py`` share a filename -- so the bare name would look up the wrong
    entry, or find none and skip the file without saying so.

    Raises :class:`size_baseline.NotInPackage` when the file is not in the
    package (determinate: nothing to check) and
    :class:`size_baseline.AmbiguousName` when two keys are plausible and no file
    on disk settles it. The caller reports the second rather than skipping
    (QA #164 P1).
    """
    return ms.relative_name(path, ms.SOURCE_DIR)


@dataclass
class Issue:
    """One finding. ``level`` is ``block`` or ``warn``."""

    level: str
    code: str
    detail: str
    path: str = ""
    fix: str = ""

    def as_dict(self) -> dict:
        return {"level": self.level, "code": self.code, "path": self.path,
                "detail": self.detail, "fix": self.fix}


@dataclass
class Report:
    findings: list[Issue] = field(default_factory=list)

    def add(self, level: str, code: str, detail: str, *, path: str = "",
            fix: str = "") -> None:
        self.findings.append(Issue(level, code, detail, path, fix))

    @property
    def blocks(self) -> list[Issue]:
        return [f for f in self.findings if f.level == "block"]

    @property
    def warns(self) -> list[Issue]:
        return [f for f in self.findings if f.level == "warn"]


# --------------------------------------------------------------------- inputs
def changed_files(base: str) -> list[Path]:
    """Files this change touched, from git. Empty when git cannot answer.

    A check that did not run must never look clean, so a git failure is raised
    rather than swallowed -- the caller turns it into rc=2.
    """
    out = subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--name-only", "--diff-filter=ACMR", base],
        check=False,
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise RuntimeError(f"git diff {base} failed: {out.stderr.strip()}")
    return [ROOT / line.strip() for line in out.stdout.splitlines() if line.strip()]


def _blob(path: Path, ref: str) -> str | None:
    """The file at ``ref``, or ``None`` when it did not exist there."""
    out = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{ref}:{_rel(path)}"],
        check=False,
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return out.stdout if out.returncode == 0 else None


def _parse(text: str):
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


# --------------------------------------------------------------------- checks
def is_page_module(tree) -> bool:
    """A module whose job is markup: no top-level class, and markup in it.

    Two signals, either is enough: it imports :mod:`html` (every page module
    does, to escape values), or it carries a module-level multi-line string
    constant (the stylesheet modules are exactly one such constant). No
    filename list to keep in sync with reality.
    """
    if tree is None:
        return False
    if any(isinstance(node, ast.ClassDef) for node in tree.body):
        return False
    for node in tree.body:
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] in PAGE_IMPORTS for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in PAGE_IMPORTS:
                return True
        elif isinstance(node, ast.Assign):
            value = node.value
            if (isinstance(value, ast.Constant) and isinstance(value.value, str)
                    and value.end_lineno and value.end_lineno > value.lineno + 1):
                return True
    return False


def _uses_self(node) -> bool:
    """Whether a function touches ``self``/``cls`` -- read from the AST, not grep.

    ``grep self`` counts the word inside comments and docstrings, which is the
    wrong answer in both directions: #148's ``_project_name`` is pure while its
    docstring discusses ``self``, and a function can reach instance state
    through a differently-named argument.
    """
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in ("self", "cls"):
            return True
    return False


def check_pure_function_in_big_file(changed: list[Path], base: str,
                                   report: Report) -> None:
    """New top-level functions must not land in a file over the line.

    ``block`` in an ordinary module (#148's defect); ``warn`` in a page module,
    where every function is pure by nature -- the worker decides.

    Cannot see: whether the function belongs in that module by *meaning*. A pure
    helper that is only used by that file's own logic is arguably fine; this
    check has no way to tell, which is why the page case is a warning.
    """
    for path in changed:
        if path.suffix != ".py" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = _parse(text)
        if tree is None:
            continue
        logic = ms.logic_lines(text, tree)
        if logic <= ms.LOGIC_TARGET:
            continue
        before = _blob(path, base)
        before_tree = _parse(before) if before is not None else None
        known = {node.name for node in (before_tree.body if before_tree else [])
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        added = [node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name not in known]
        page = is_page_module(tree)
        for node in added:
            if _uses_self(node):
                continue
            report.add(
                "warn" if page else "block",
                "pure_fn_in_big_file",
                f"新增纯函数 {node.name}() 写进 {logic} 逻辑行文件"
                + ("（页面模块，按用户 2026-11-29 令降级为告警）" if page else ""),
                path=f"{_rel(path)}:{node.lineno}",
                fix="搬到新模块，或在交付里写「为何不能拆」" if page
                else "搬到新模块；超线部分也要拆（worker.md §3.1）")


def check_big_file_growth(changed: list[Path], base: str, report: Report) -> None:
    """An already-large file must not grow past its baseline by more than the
    allowance. Reuses :mod:`module_size`, so the numbers agree with the report
    the delivery quotes.

    Cannot see: whether the growth is justified. A genuinely necessary addition
    to ``engine.py`` still fails this -- the fix is to split, not to argue.
    """
    for path in changed:
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            key = _baseline_key(path)
        except sb.NotInPackage:
            continue          # determinate: this file is not in the measured package
        except ValueError as exc:
            # Ambiguous rather than absent. Skipping it silently is the blind
            # spot this check exists to remove (QA #164 P1): say it out loud.
            report.add("block", "baseline_key_unresolved",
                       f"算不出基线键：{exc}", path=_rel(path),
                       fix="用绝对路径或仓内相对路径传入；确属新文件则补进 BASELINE")
            continue
        base_lines = ms.BASELINE.get(key)
        if base_lines is None:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = _parse(text)
        logic = ms.logic_lines(text, tree)
        code = ms.code_lines(text)
        # The baseline tables are physical/code lines; compare the same column.
        if logic > base_lines + ms.GROWTH_ALLOWANCE:
            report.add("block", "big_file_grew",
                       f"逻辑行 {logic}，基线 {base_lines}，超容差 "
                       f"{ms.GROWTH_ALLOWANCE}",
                       path=_rel(path),
                       fix="拆出新增部分到新模块")
        elif code > base_lines + ms.GROWTH_ALLOWANCE:
            report.add("warn", "big_file_grew_code",
                       f"代码行 {code}，物理基线 {base_lines}，超容差 "
                       f"{ms.GROWTH_ALLOWANCE}",
                       path=_rel(path),
                       fix="确认新增是逻辑而非注释；拆出可拆部分")


def check_tests_touched(changed: list[Path], report: Report) -> None:
    """Source changed but no test changed: a warning, never a block.

    A pure refactor or a docstring edit needs no test, and blocking it teaches
    people to add an empty test file -- which is worse than no test.
    """
    src = [p for p in changed if p.suffix == ".py" and not _is_test(p)]
    tst = [p for p in changed if p.suffix == ".py" and _is_test(p)]
    if src and not tst:
        report.add("warn", "no_test",
                   f"改了 {len(src)} 个源文件但没改任何测试",
                   fix="补测试，或在交付里写「为何不需要」")


def _is_test(path: Path) -> bool:
    """True for a test file: under ``tests/``, or named ``test_*``.

    ``"test" in p.parts`` was always true, because ``Path.parts`` holds the
    **filename** as its last element and every file here starts with ``test_``;
    so a diff that added ``tests/test_x.py`` still reported "changed 9 source
    files but no tests" (measured on #156). Which directory a file lives in is
    the fact this check needs.
    """
    return "tests" in path.parts or path.name.startswith("test_")


# ----------------------------------------------------------------------- run
def run(*, base: str, changed: list[Path], comment: str, issue_body: str,
        with_privacy: bool = True) -> Report:
    """Every check, in the order a delivery is written: code first, then words.

    ``comment`` empty skips the text checks (4-6) -- a caller without a draft
    still gets the AST half, which is where the #148 defect lives.
    """
    import delivery_gates as gates
    import delivery_text as text

    report = Report()
    check_pure_function_in_big_file(changed, base, report)
    check_big_file_growth(changed, base, report)
    check_tests_touched(changed, report)
    if comment:
        text.check_comment_fields(comment, report)
        text.check_counterexample_evidence(comment, report)
    text.check_scope(issue_body, changed, report)
    gates.check_lint(changed, report)
    if with_privacy:
        gates.check_privacy(report)
    return report


def render(report: Report, as_json: bool = False) -> str:
    """Blocks first, then warnings: the reader fixes in that order."""
    if as_json:
        return json.dumps({"blocks": [f.as_dict() for f in report.blocks],
                           "warns": [f.as_dict() for f in report.warns]},
                          ensure_ascii=False, indent=1)
    lines = []
    if report.blocks:
        lines.append(f"阻断（{len(report.blocks)}）— 必须先修:")
        for f in report.blocks:
            where = f"  {f.path}" if f.path else ""
            lines.append(f"  [{f.code}]{where}")
            lines.append(f"      {f.detail}")
            if f.fix:
                lines.append(f"      → {f.fix}")
    if report.warns:
        lines.append(f"警告（{len(report.warns)}）— 交付里逐条回应为何接受:")
        for f in report.warns:
            where = f"  {f.path}" if f.path else ""
            lines.append(f"  [{f.code}]{where}")
            lines.append(f"      {f.detail}")
    if not report.findings:
        lines.append("全过：无阻断项、无警告项。")
    return "\n".join(lines)
