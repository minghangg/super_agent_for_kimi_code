"""Report file size, function size and missing module docstrings.

Why this exists (user ruling 2026-11-25)
----------------------------------------
The repository had a rule about **where** code goes and a rule about **how big**
a file may get, but nothing that measured either one. ``engine.py`` grew from
599 to 5787 lines over 76 commits, none of which added 5000 lines -- each added
a few dozen. A rule with no measurement is a wish.

This tool is the measurement. It is a **report**, not a refactor: it never
changes code. Its job is to make the numbers visible in a delivery so a reviewer
can see whether a change made the debt bigger.

Thresholds and their sources
----------------------------
* **300 logic lines per file** -- this repository's target
  (``engine_incremental_architecture.md``), judged on :func:`logic_lines` so
  markup does not count. A **target, not a wall**: over it is reported and the
  delivery owes a written reason.
* **750 lines per file** -- SonarQube S104's default; the industry alarm level.
* **40 lines per function** -- Google Python Style Guide §3.18.
* **module docstring required** -- Google Python Style Guide §3.8.2.

A docstring **counts toward** ``logic_lines``, and that is deliberate (user
ruling 2026-11-29): a docstring is content someone has to read, so it costs the
same as code. Only *embedded documents* are exempt, and the exemption is decided
by the AST -- a multi-line string constant that is not a docstring -- not by a
list of blessed files. Exempting docstrings would reward moving the explanation
out of ``#`` comments into a triple-quoted block to save a number that measures
nothing.

:func:`over_budget` decides which the exit code enforces: recorded debt
(``size_baseline.BASELINE``) never fails for being big; a **new** file over the
300 target does, as does a recorded file growing past the allowance.

Exit codes: ``0`` = nothing over budget and growing; ``1`` = at least one file
grew past its baseline or a new violation appeared; ``2`` = could not read the
input (a check that did not run must never look clean).

Usage::

    python tools/module_size.py                # full report
    python tools/module_size.py --files        # only files over budget (fails)
    python tools/module_size.py --target       # only files over 300 logic lines
    python tools/module_size.py --docstrings   # only missing module docstrings
    python tools/module_size.py --json         # machine-readable
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "super_agent"

#: Files this report does not measure, with the reason. **An exclusion must be
#: written down**: an unstated one makes "clean" mean "clean where I looked",
#: which is how a 357-line file stayed invisible while the report printed "判据
#: 失败：无".
EXCLUDED = {
    # The measurement tool itself. Over the target it enforces (368 logic
    # lines), kept as historical debt for the same reason the super_agent
    # baselines are: a file nobody may touch can never shrink.
    "module_size.py",
}

#: SonarQube S104's default. Not this repository's target -- see the docstring.
FILE_ALARM = 750
#: Google Python Style Guide §3.18.
FUNC_ALARM = 40
#: This repository's own target (``engine_incremental_architecture.md``). A target,
#: not a wall -- ``worker.md`` §3.1.1. Judged on :func:`logic_lines`, so markup and
#: other embedded documents do not count against a page module (user 2026-11-29).
LOGIC_TARGET = 300

#: How many lines an existing large file may grow before it is a failure.
#: Not zero: an ordinary edit adds a few lines, and forbidding that forbids the
#: cleanup the rule asks for -- nobody can refactor a file they are not allowed
#: to touch. Large enough for a real fix, small enough that "just add it here"
#: still gets noticed.
GROWTH_ALLOWANCE = 30

#: The baseline tables live in :mod:`size_baseline` -- data, not logic, and a
#: split of this file (``worker.md`` §3.1). The sibling directory goes on the
#: path here because the tests load this module by file path, where the script's
#: own directory is not on it (measured: ``ModuleNotFoundError``).
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from size_baseline import BASELINE, CODE_BASELINE, relative_name


def code_lines(text: str) -> int:
    """Lines that carry code: no blanks, no ``#``-only lines.

    Deliberately crude. A line that ends in a comment still counts as code, and
    a docstring counts as code - both are content someone has to read. Only two
    things are free: whitespace, and a line whose first non-space character is
    ``#``. Anything finer (AST node counts, token counts) stops being something
    a person can check by looking, and a number nobody can verify is not a rule.
    """
    return sum(1 for line in text.splitlines()
               if line.strip() and not line.strip().startswith("#"))


def _template_spans(text: str, tree) -> set[int]:
    """Line numbers that are **entirely** inside a multi-line string constant.

    This is the exemption's measurement (user ruling 2026-11-29). A workbench page
    module is mostly HTML; ``workbench_ui_style.py`` is one CSS string and nothing
    else. Counting those lines as logic says the file is 203 lines of code when it
    holds one assignment, and the only way to satisfy such a count is to squash the
    markup onto fewer lines -- which makes it worse, not smaller.

    So markup and SQL and any other embedded document is *data*, not logic. The line
    is drawn at the AST: a ``str`` constant that spans more than one line and is not
    a module/class/function docstring. Single-line strings stay counted, because a
    line that also runs code is a line someone has to read.

    Only the lines the document *occupies by itself* are free. The opening line of
    ``STYLE = \"\"\"`` also holds an assignment, and the closing ``\"\"\"`` may share a
    line with code; both still count. That distinction is not cosmetic -- charging
    the whole span lets a writer hide a statement inside a template's first line and
    have it vanish from the count.

    Why not a per-file exemption list? A list needs a person to decide each entry,
    and the decision is exactly the judgement the rule is trying to remove. The AST
    answers the same question mechanically, and the number can be re-derived by
    anyone who runs the tool.
    """
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = node.body
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            docstring_lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    source = text.splitlines()
    spans: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        end = node.end_lineno or node.lineno
        if end <= node.lineno:
            continue
        for line in range(node.lineno, end + 1):
            if line in docstring_lines:
                continue
            raw = source[line - 1] if line - 1 < len(source) else ""
            if line == node.lineno and raw[:node.col_offset].strip():
                continue          # code before the string opens: the line counts
            if line == end and raw[node.end_col_offset:].strip():
                continue          # code after the string closes: the line counts
            spans.add(line)
    return spans


def logic_lines(text: str, tree) -> int:
    """Lines that carry **behaviour**: no blanks, no ``#`` lines, no embedded documents.

    ``code_lines`` answers "how much text is here"; this answers "how much of it
    runs". The difference is the page modules: markup is a string constant, so it
    is data. Two rules read different numbers on purpose --

    * growth of ``code_lines`` still fails, because adding markup to a page is a
      real change someone has to review;
    * the 300-line target is judged on ``logic_lines``, because that is the count
      a page module can actually satisfy.

    A file that does not parse returns the ``code_lines`` count, so an unreadable
    file never looks exempt.
    """
    if tree is None:
        return code_lines(text)
    skip = _template_spans(text, tree)
    return sum(1 for number, line in enumerate(text.splitlines(), start=1)
               if line.strip() and not line.strip().startswith("#")
               and number not in skip)


def _parse(path: Path):
    """The module AST, or ``None`` when it does not parse.

    A syntax error is reported, not raised: one unparsable file must not stop
    the other sixty from being measured, and it must not read as "fine".
    """
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def scan_file(path: Path, root: Path | None = None) -> dict:
    """Size facts for one module. ``error`` is set when it could not be read.

    ``path`` on the row is :func:`relative_name` below ``root``, so a module in
    ``decide_watch_parts/`` is keyed as such rather than by a filename that may
    belong to another directory (#164).
    """
    key = relative_name(path, root or SOURCE_DIR)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"path": key, "error": str(exc)}
    tree = _parse(path)
    if tree is None:
        return {"path": key, "error": "does not parse"}
    funcs = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            funcs.append({"name": node.name, "line": node.lineno, "lines": length})
    funcs.sort(key=lambda f: f["lines"], reverse=True)
    return {
        "path": key,
        "lines": len(text.splitlines()),
        "code_lines": code_lines(text),
        "logic_lines": logic_lines(text, tree),
        "docstring": bool(ast.get_docstring(tree)),
        "functions": len(funcs),
        "long_functions": [f for f in funcs if f["lines"] > FUNC_ALARM],
    }


def scan(root: Path = SOURCE_DIR) -> list[dict]:
    """Every module under ``root`` recursively, minus :data:`EXCLUDED`.

    **Recursive since #164.** The scan used ``root.glob("*.py")`` and so measured
    only the top level: 62 modules under ``super_agent/*_parts/``, ``github/`` were
    never counted, and ``--target`` printed "no oversize file" while
    ``decide_watch_parts/liveness.py`` sat at 609 logic lines. Splitting a big
    file into a subpackage made it invisible -- "refactor" as an exemption. A
    blind spot is not a smaller repository.

    The exclusion is a **declared decision, not a silence** (user 2026-11-30):
    ``tools/`` was never scanned, and the report said "扫描 132 个模块" without
    saying which 132 -- so "module_size says clean" read as "the whole repository
    is clean" when it meant "the ``super_agent/`` package is". Naming the
    exclusion here makes the next reader check the same thing instead of
    rediscovering it: pass ``root=Path("tools")`` to measure the other side.

    ``module_size.py`` itself is on the list: it is over the target it enforces.
    That is the same "historical debt, not a gate" position the ``super_agent/``
    baseline takes -- refusing to touch it would make the debt permanent -- and
    putting it here says so once instead of leaving the next person to find it.
    """
    if not root.is_dir():
        return []
    return [scan_file(p, root) for p in sorted(root.rglob("*.py"))
            if p.name not in EXCLUDED]


def over_target(rows: list[dict]) -> list[dict]:
    """Files over the repository's own 300-line target, judged on logic lines.

    **Reported, never failed.** ``worker.md`` §3.1.1 calls 300 a target and not a
    wall, so the exit code must not turn it into one -- a check that blocks every
    page module gets switched off, and then nothing is measured at all. What QA
    needs is the number and the file, so the delivery can say why it could not be
    split; that is what this returns.

    The count is :func:`logic_lines`, not physical and not ``code_lines``: a page
    module is mostly one HTML string, and charging it for its own markup leaves
    only two ways to comply, deleting markup or squashing it onto fewer lines.
    Neither makes the file smaller in any sense a reader cares about.
    """
    return [row for row in rows
            if "error" not in row and row.get("logic_lines", 0) > LOGIC_TARGET]


def over_budget(rows: list[dict]) -> list[dict]:
    """Files whose size is a **violation**, i.e. what the exit code refuses.

    The rule this encodes (user ruling 2026-11-25): **a file that was already
    over the line is never a failure for being big.** Blocking those would stop
    work on exactly the code that needs work, and the first thing a blocked
    person does is route around the rule -- a second implementation beside the
    old one, which is worse than the debt. ``worker.md`` §3.1.1 states the same
    thing from the other side: refusing to edit a large file is a P0, because it
    makes the debt permanent.

    So only two things fail:

    * **a file that was under the line and went over it** -- a new problem,
      introduced by this change. Since #164 the line a new file must stay under
      is the 300 **logic** lines every other judgement uses, not the 750 alarm:
      keying new files on the alarm alone left a 400-logic-line module in a
      subpackage passing, which is the same blind spot the recursion removed;
    * **an existing large file that grew by more than ``GROWTH_ALLOWANCE``** --
      a tolerance, not a ban: ordinary edits add a few lines, and a rule that
      forbids that forbids the cleanup it is asking for. The target is
      ``engine_incremental_architecture.md`` §十一's "net -10% per change", but
      that is a goal reported by the tool, not a gate it enforces.

    Everything else is reported and exits 0.
    """
    out = []
    for row in rows:
        if "error" in row:
            continue
        name, lines = row["path"], row["lines"]
        code = row.get("code_lines", 0)
        logic = row.get("logic_lines", 0)
        base = BASELINE.get(name)
        code_base = CODE_BASELINE.get(name)
        if base is None:
            if logic > LOGIC_TARGET:
                out.append({**row, "baseline": None,
                            "reason": f"new file over {LOGIC_TARGET} logic lines"
                                      f" ({logic})"})
            elif lines > FILE_ALARM:
                out.append({**row, "baseline": None,
                            "reason": f"new file over {FILE_ALARM}"})
        elif lines > base + GROWTH_ALLOWANCE:
            out.append({**row, "baseline": base,
                        "reason": f"grew {lines - base} lines past {base}"
                                  f" (allowance {GROWTH_ALLOWANCE})"})
        # The code-line half. A file may keep its physical size while its logic
        # grows, or shrink its logic while prose fills the gap; neither is a
        # smaller file, and only this count can see either.
        if code_base is not None and code > code_base + GROWTH_ALLOWANCE:
            out.append({**row, "baseline": code_base,
                        "reason": f"code lines grew {code - code_base} past"
                                  f" {code_base} (allowance {GROWTH_ALLOWANCE})"})
    return out


def cleanup_status(rows: list[dict]) -> list[dict]:
    """Existing large files and whether a change shrank them.

    Reported, never failed. This is the "边改边打扫" signal: a delivery that
    touches ``engine.py`` should show a smaller number than the baseline, and
    the reviewer can see at a glance whether it did.
    """
    out = []
    for row in rows:
        if "error" in row:
            continue
        base = BASELINE.get(row["path"])
        if base is None:
            continue
        delta = row["lines"] - base
        out.append({**row, "baseline": base, "delta": delta,
                    "cleaned": delta < 0})
    return out


def missing_docstrings(rows: list[dict]) -> list[str]:
    return [r["path"] for r in rows if "error" not in r and not r["docstring"]]


def render(rows: list[dict], as_json: bool = False,
           root: Path | None = None) -> str:
    """The report. ``root`` is echoed back so "clean" always says where."""
    if as_json:
        return json.dumps({"files": rows, "alarm": FILE_ALARM,
                           "function_alarm": FUNC_ALARM,
                           "scope": str(root or SOURCE_DIR),
                           "excluded": sorted(EXCLUDED),
                           "python_version": sys.version.split()[0]},
                          ensure_ascii=False, indent=1)
    lines = []
    over = over_budget(rows)
    debt = cleanup_status(rows)
    errors = [r for r in rows if "error" in r]
    lines.append(f"扫描 {len(rows)} 个模块；单文件告警线 {FILE_ALARM} 行，"
                 f"函数告警线 {FUNC_ALARM} 行")
    # The version is part of the answer, not decoration (#166): 3.13 (PEP 701)
    # splits an f-string into one Constant per literal fragment, so the same
    # source measures a different ``logic_lines`` than 3.10 does -- measured on
    # console.py, 1160 vs 1146. A number without its interpreter cannot be
    # compared with the previous report.
    lines.append(f"  解释器 Python {sys.version.split()[0]}（3.13 的 f-string "
                 f"AST 与 3.10 不同，逻辑行数会差几个）")
    lines.append(f"  范围 {root or SOURCE_DIR}；"
                 f"排除 {', '.join(sorted(EXCLUDED)) or '无'}")
    lines.append("")
    if over:
        lines.append(f"判据失败（{len(over)}）:")
        for row in over:
            base = row["baseline"]
            tag = f"基线 {base}" if base is not None else "无基线"
            lines.append(f"  {row['lines']:6d}  {row['path']:22s} {tag}  {row['reason']}")
    else:
        lines.append("判据失败: 无")
    if debt:
        cleaned = [d for d in debt if d["cleaned"]]
        lines.append("")
        lines.append(f"历史超线（{len(debt)}）— 不判失败；改它时目标是净降:")
        lines.append(f"  {'物理':>6s} {'代码':>6s} {'逻辑':>6s}  {'文件':22s} {'基线':>5s}  变化")
        for row in sorted(debt, key=lambda d: d["lines"], reverse=True):
            mark = f"净降 {-row['delta']}" if row["cleaned"] else (
                f"+{row['delta']}" if row["delta"] else "未变")
            code = row.get("code_lines", 0)
            code_base = CODE_BASELINE.get(row["path"])
            code_delta = code - code_base if code_base is not None else 0
            code_mark = "—" if code_base is None else (
                f"代码 {code_delta:+d}" if code_delta else "代码 0")
            lines.append(f"  {row['lines']:6d} {code:6d}  {row['path']:22s}"
                         f" {row['baseline']:5d}  {mark}  {code_mark}")
        if cleaned:
            lines.append(f"  本次已打扫 {len(cleaned)} 个")
    long_funcs = [(f["lines"], r["path"], f["name"], f["line"])
                  for r in rows if "error" not in r for f in r["long_functions"]]
    long_funcs.sort(reverse=True)
    lines.append("")
    lines.append(f"超 {FUNC_ALARM} 行的函数: {len(long_funcs)} 个"
                 + (f"（最长 {long_funcs[0][0]} 行）" if long_funcs else ""))
    for n, path, name, line in long_funcs[:5]:
        lines.append(f"  {n:4d}  {path}:{line}  {name}()")
    missing = missing_docstrings(rows)
    lines.append("")
    lines.append(f"缺模块 docstring: {len(missing)} 个"
                 + (f" {missing}" if missing else ""))
    over_line = over_target(rows)
    lines.append("")
    lines.append(f"超 {LOGIC_TARGET} 逻辑行（{len(over_line)}）— 目标，不是硬墙；"
                 f"超线须给 理由：＋已试：")
    for row in sorted(over_line, key=lambda r: r["logic_lines"], reverse=True):
        lines.append(f"  {row['logic_lines']:6d} 逻辑 / {row['code_lines']:5d} 代码 /"
                     f" {row['lines']:5d} 物理  {row['path']}")
    if errors:
        lines.append("")
        lines.append(f"读不到（{len(errors)}）:")
        for row in errors:
            lines.append(f"  {row['path']}: {row['error']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, root: Path = SOURCE_DIR) -> int:
    parser = argparse.ArgumentParser(description="Report file/function size and docstrings.")
    parser.add_argument("--files", action="store_true", help="只列超预算文件")
    parser.add_argument("--docstrings", action="store_true", help="只列缺 docstring 的文件")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--target", action="store_true",
                        help=f"只列超 {LOGIC_TARGET} 逻辑行的文件（报告，不判失败）")
    args = parser.parse_args(argv)

    rows = scan(root)
    if not rows:
        # A scan that did not run must never look clean.
        print(f"[module_size] 扫不到任何模块：{root}", file=sys.stderr)
        return 2

    if args.files:
        over = over_budget(rows)
        for row in over:
            print(f"{row['lines']:6d}  {row['path']}  {row['reason']}")
        return 0 if not over else 1
    if args.docstrings:
        missing = missing_docstrings(rows)
        for name in missing:
            print(name)
        return 0 if not missing else 1
    if args.target:
        # Reported, not failed: the 300 target is a target (worker.md §3.1.1).
        over = over_target(rows)
        for row in over:
            print(f"{row['logic_lines']:6d} 逻辑 / {row['code_lines']:5d} 代码 /"
                  f" {row['lines']:5d} 物理  {row['path']}")
        return 0

    print(render(rows, as_json=args.json, root=root))
    if any("error" in r for r in rows):
        return 2
    return 0 if not over_budget(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
