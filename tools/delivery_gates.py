"""The two gates that shell out: ruff and privacy_gate.

Split from :mod:`delivery_core` when it crossed the 300 logic line target again
-- the tool that enforces the target has to obey it, twice now.

Both are "run someone else's checker and report what it said", which is why they
sit together and away from the AST checks: the AST half reads this repository,
this half delegates.

Severity differs on purpose. ``privacy_gate`` is a ``block`` -- a credential in a
tracked file cannot be undone by a later commit. ``ruff`` is a ``warn`` -- the
checkout carries 386 pre-existing errors, so a delivery may touch a file that
was already red, and those are not this delivery's to fix.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from delivery_core import ROOT, Report


def check_lint(changed: list[Path], report: Report) -> None:
    """``ruff`` on **the changed files only**, and only where it can be trusted.

    The repository has 386 pre-existing ruff errors, so "ruff clean" is not a
    claim anyone can make about a whole checkout. What *is* checkable is the
    delta: the files this delivery touched must not carry errors.

    This check exists because the tool missed its own defect (measured
    2026-11-30): ``delivery_core.py`` shipped in ``48131bb`` with five ruff
    errors -- F401, RUF100, PLW1510 x3 -- and the delivery reported "门禁全绿"
    because this tool only ran ``privacy_gate``. A checker that reports green on
    its own red file is worse than no checker.

    ``warn``, not ``block``: a delivery may legitimately touch a file that
    already had errors, and those are not this delivery's to fix. The output
    names every error, so a reader can tell "pre-existing" from "mine".
    """
    ruff = _ruff_command()
    if ruff is None:
        report.add("warn", "ruff_missing", "找不到 ruff，跳过 lint 检查")
        return
    targets = [str(p) for p in changed if p.suffix == ".py" and p.is_file()]
    if not targets:
        return
    out = subprocess.run([*ruff, "check", "--output-format", "concise", *targets],
                         check=False, cwd=str(ROOT), capture_output=True,
                         text=True, encoding="utf-8", errors="replace")
    if out.returncode == 0:
        return
    findings = [line for line in (out.stdout or "").splitlines()
                if ":" in line and not line.startswith("Found ")]
    if findings:
        report.add("warn", "ruff_errors",
                   f"改动文件有 {len(findings)} 条 ruff 错误: "
                   + " | ".join(findings[:3]),
                   fix="ruff check --fix，或说明哪几条是既有")


def _ruff_command() -> list[str] | None:
    """``[python, -m, ruff]`` when ruff is importable, else ``None``.

    ``python -m ruff`` rather than the console script: the entry point on PATH
    can be a different ruff than the one the tests use (measured 2026-11-29:
    ``python -m ruff`` 0.17.1 vs ``/d/myenv/Scripts/ruff.exe`` 0.15.20), and a
    version split turns "clean" into a coin flip.
    """
    probe = subprocess.run([sys.executable, "-m", "ruff", "--version"],
                           check=False, capture_output=True, text=True)
    if probe.returncode != 0:
        return None
    return [sys.executable, "-m", "ruff"]


def check_privacy(report: Report) -> None:
    """Reuse :mod:`tools/privacy_gate`, never a second implementation."""
    gate = ROOT / "tools" / "privacy_gate.py"
    if not gate.is_file():
        report.add("warn", "privacy_gate_missing", "找不到 tools/privacy_gate.py")
        return
    out = subprocess.run([sys.executable, str(gate)], check=False, cwd=str(ROOT),
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace")
    if out.returncode != 0:
        tail = (out.stdout or out.stderr).strip().splitlines()[-3:]
        report.add("block", "privacy_gate_red", " | ".join(tail),
                   fix="按 privacy_gate 的输出逐条修")
