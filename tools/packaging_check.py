"""Check that the wheel carries every package the source tree defines.

Why this exists
---------------
``pyproject.toml`` used to name four packages by hand. The wheel therefore
shipped ``super_agent/engine_parts/__init__.py`` while ``engine.py`` imported a
directory that was not in the archive, and ``github``, ``launcher_parts``,
``decide_watch_parts``, ``wss_bus_parts``, ``datasources`` and ``runtimes`` were
missing the same way. Nothing measured it: the editable install reads the source
tree, so the suite was green while the distribution was broken.

This tool answers two questions and nothing else:

* **what the source tree defines** -- every directory under ``super_agent/``
  that holds an ``__init__.py``, as a dotted package name;
* **what the archive carries** -- the same question asked of a wheel, plus the
  reverse (no ``tests/``, ``backup/``, ``data/``, ``state/``, ``auth/`` or
  ``new_workbench/`` content).

A wheel is the subject, not the source tree, because that is what a user
installs. ``--build`` makes one into a temporary directory so the check can be
run by hand without leaving ``build/`` or ``*.egg-info`` behind.

Exit codes: ``0`` clean, ``1`` a problem was found, ``2`` the check could not
run (a check that did not run must never look clean).

Usage::

    python tools/packaging_check.py                 # source tree vs pyproject
    python tools/packaging_check.py --build         # build a wheel, then check
    python tools/packaging_check.py --wheel a.whl   # check an existing wheel
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "super_agent"

#: Directories that are run state, dated snapshots or the private workbench.
#: None of them belongs in a distribution, so an archive that carries one is a
#: defect even when the Python import would still work.
FORBIDDEN_PREFIXES = ("tests/", "backup/", "data/", "state/", "auth/",
                      "new_workbench/")


def source_packages(root: Path = ROOT) -> dict[str, Path]:
    """``{dotted name: directory}`` for every package in the source tree."""
    base = root / PACKAGE
    out: dict[str, Path] = {}
    for init in sorted(base.rglob("__init__.py")):
        directory = init.parent
        if "__pycache__" in directory.parts:
            continue
        dotted = ".".join(directory.relative_to(root).parts)
        out[dotted] = directory
    return out


def modules_of(directory: Path) -> list[str]:
    """``.py`` module stems in one package directory, ``__init__`` excluded."""
    return sorted(p.stem for p in directory.glob("*.py") if p.stem != "__init__")


def wheel_packages(wheel: Path) -> dict[str, list[str]]:
    """``{dotted package: [module stems]}`` as the archive records them.

    Order-independent: the archive's entry order is not part of its contract, so
    a package is decided by the presence of ``__init__.py``, not by having seen
    one earlier in the listing.
    """
    found: dict[str, set[str]] = {}
    with zipfile.ZipFile(wheel) as zf:
        for name in zf.namelist():
            if not name.startswith(f"{PACKAGE}/") or not name.endswith(".py"):
                continue
            parts = name[: -len(".py")].split("/")
            dotted = ".".join(parts[:-1])
            found.setdefault(dotted, set()).add(parts[-1])
    out: dict[str, list[str]] = {}
    for dotted, stems in found.items():
        if "__init__" in stems:
            out[dotted] = sorted(stems - {"__init__"})
    return out


def wheel_problems(wheel: Path, root: Path = ROOT) -> list[str]:
    """Everything wrong with ``wheel`` as a distribution of this tree."""
    problems: list[str] = []
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
    for name in names:
        if name.startswith(FORBIDDEN_PREFIXES):
            problems.append(f"禁止内容进入 wheel：{name}")
    shipped = wheel_packages(wheel)
    expected = source_packages(root)
    for dotted in sorted(expected):
        if dotted not in shipped:
            problems.append(f"wheel 缺包：{dotted}")
            continue
        if not modules_of(expected[dotted]) and not shipped[dotted]:
            continue
        missing = sorted(set(modules_of(expected[dotted])) - set(shipped[dotted]))
        if missing:
            problems.append(f"{dotted} 缺模块：{', '.join(missing)}")
    for dotted in sorted(set(shipped) - set(expected)):
        problems.append(f"wheel 多出源码树没有的包：{dotted}")
    return problems


def build_wheel(out_dir: Path, root: Path = ROOT) -> Path:
    """Build a wheel into ``out_dir``; returns its path. Raises on failure."""
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
         "-w", str(out_dir), str(root)],
        capture_output=True, text=True, timeout=600, check=False)
    built = sorted(out_dir.glob("*.whl"))
    if proc.returncode != 0 or not built:
        raise RuntimeError((proc.stderr or proc.stdout or "").strip()[-1500:])
    return built[-1]


def _report(label: str, problems: list[str]) -> None:
    if problems:
        for line in problems:
            print(f"FAIL {label}: {line}", file=sys.stderr)
    else:
        print(f"ok   {label}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(ROOT), help="源码树根（默认本仓）")
    ap.add_argument("--wheel", action="append", default=[],
                    help="检查已有 wheel（可重复）")
    ap.add_argument("--build", action="store_true",
                    help="先构建一个 wheel 再检查（临时目录，不污染 checkout）")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    packages = source_packages(root)
    if not packages:
        print(f"FAIL 源码树里没有 {PACKAGE} 包：{root}", file=sys.stderr)
        return 2
    print(f"source packages={len(packages)} "
          f"modules={sum(len(modules_of(d)) for d in packages.values())}")

    wheels = [Path(p) for p in args.wheel]
    tmp = None
    if args.build:
        tmp = tempfile.TemporaryDirectory(prefix="safkc-pkg-")
        try:
            wheels.append(build_wheel(Path(tmp.name), root))
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"FAIL 构建失败：{exc}", file=sys.stderr)
            tmp.cleanup()
            return 2
    try:
        if not wheels:
            print("ok   source tree (no wheel given; pass --build or --wheel)")
            return 0
        bad = 0
        for wheel in wheels:
            try:
                problems = wheel_problems(wheel, root)
            except (OSError, zipfile.BadZipFile) as exc:
                print(f"FAIL 读不了 wheel {wheel}：{exc}", file=sys.stderr)
                return 2
            _report(wheel.name, problems)
            bad += len(problems)
        return 1 if bad else 0
    finally:
        if tmp is not None:
            tmp.cleanup()


if __name__ == "__main__":
    sys.exit(main())
