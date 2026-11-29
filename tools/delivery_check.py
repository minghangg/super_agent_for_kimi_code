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

Three files, split at the 300 logic line target the tool itself enforces:

* :mod:`delivery_core` -- the AST checks (1-3) and the runner;
* :mod:`delivery_text` -- the checks on the delivery's own words (4-6);
* this file -- argument parsing and the exit code.

What this is not
----------------
Not a test runner and not a replacement for QA. It is static: it cannot tell you
whether the code is *correct*, only whether the delivery contradicts a fact that
is already on disk. :func:`delivery_core.run` carries the per-check list of what
it cannot see.

Severity is a **decision, not a discovery** (user ruling 2026-11-29)
--------------------------------------------------------------------
"页面文件是要宽松的，所以只能给告警，最后用 worker 来判断."

A page module is mostly markup, and *every* function in it is pure -- measured on
``workbench_ui_projects_page.py``: 13 top-level functions, all ``uses_self=False``.
So the rule "a new pure function must not land in a file over 300 lines" would
flag all 13 the moment the file crossed 300, which is not a defect but the normal
shape of a page. :func:`delivery_core.is_page_module` decides from the AST, and
the finding is ``warn`` there instead of ``block``.

Exit codes
----------
``0`` nothing to report; ``1`` at least one ``block``; ``2`` no block but at
least one ``warn``, or the input could not be read. ``2`` is not a failure: it is
"read these before posting".

Usage::

    python tools/delivery_check.py --issue 149 --base HEAD~1
    python tools/delivery_check.py --issue 149 --base HEAD~1 \\
        --comment-file D:/temp_safkc/iss149_delivery.md
    python tools/delivery_check.py --json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import delivery_core as core  # noqa: E402
import delivery_text as text  # noqa: E402

ROOT = core.ROOT


def _changed_from_args(raw: list[str] | None) -> list[Path]:
    """Explicit paths, resolved against the checkout; ``git diff`` otherwise."""
    if raw is None:
        return core.changed_files(args_base())
    return [(ROOT / p).resolve() if not Path(p).is_absolute() else Path(p)
            for p in raw]


_BASE = "HEAD~1"


def args_base() -> str:
    """The base ref, set by :func:`main` before any check runs."""
    return _BASE


def _read(path_str: str, what: str) -> str | None:
    """The file's text, or ``None`` after reporting why it could not be read."""
    if not path_str:
        return ""
    path = Path(path_str)
    if not path.is_file():
        print(f"[delivery_check] {what}不存在: {path}", file=sys.stderr)
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    global _BASE
    parser = argparse.ArgumentParser(
        description="交付前自检：交付声明与仓库事实是否一致（只读）。")
    parser.add_argument("--issue", type=int, default=0, help="单号（只用于提示）")
    parser.add_argument("--base", default="HEAD~1", help="对比基准，默认 HEAD~1")
    parser.add_argument("--changed", nargs="*", default=None,
                        help="显式指定改动文件（不给则从 git diff 推）")
    parser.add_argument("--comment-file", default="",
                        help="交付评论草稿路径（不给则跳过文本类检查）")
    parser.add_argument("--issue-body-file", default="",
                        help="Issue 正文路径（用于「不改 x」边界检查）")
    parser.add_argument("--no-privacy", action="store_true",
                        help="跳过 privacy_gate（它较慢）")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    args = parser.parse_args(argv)
    _BASE = args.base

    try:
        changed = _changed_from_args(args.changed)
    except RuntimeError as exc:
        print(f"[delivery_check] 读不到改动: {exc}", file=sys.stderr)
        return 2

    comment = _read(args.comment_file, "评论草稿")
    if comment is None:
        return 2
    issue_body = _read(args.issue_body_file, "Issue 正文")
    if issue_body is None:
        return 2

    report = core.run(base=args.base, changed=changed, comment=comment,
                      issue_body=issue_body, with_privacy=not args.no_privacy)
    print(core.render(report, as_json=args.json))
    if report.blocks:
        return 1
    if report.warns:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
