"""The wheel must carry every package the source tree defines (P0-1).

Why this file exists
--------------------
``pyproject.toml`` named four packages by hand, so the archive shipped
``super_agent/engine_parts/__init__.py`` and nothing else in that directory,
while ``github``, ``launcher_parts``, ``decide_watch_parts``, ``wss_bus_parts``,
``datasources``, ``runtimes`` and ``runner_parts`` were absent outright. The
editable install reads the source tree, so the suite stayed green: the defect
existed only in the distribution.

Three questions, and each case answers one:

* **is the declaration automatic?** The expanded setuptools configuration must
  equal the set of packages the tree defines, so a new subpackage needs no edit
  here -- and a return to a literal list fails, because that list goes stale;
* **does the check see a broken archive?** A synthetic wheel missing
  ``engine_parts`` must be reported. A check that always says "ok" is the same
  defect in a new place;
* **does a real install import?** Opt-in (``SAFKC_WHEEL_SMOKE=1``): build the
  wheel, install it into a throwaway venv outside the source tree, import the
  four modules the task card names. Building in the default run would make a
  fast suite depend on network and on ``wheel`` being installed.

Run: ``python -m pytest tests/test_packaging_wheel.py -q``
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"

sys.path.insert(0, str(ROOT / "tools"))
import packaging_check  # noqa: E402


def _source_package_names() -> set[str]:
    return set(packaging_check.source_packages(ROOT))


def _expanded_packages() -> list[str]:
    """``[tool.setuptools]`` as setuptools itself reads it, or ``None``."""
    from setuptools.config import pyprojecttoml

    cfg = pyprojecttoml.read_configuration(str(PYPROJECT))
    return list((cfg.get("tool", {}).get("setuptools", {}) or {}).get("packages") or [])


def _synthetic_wheel(path: Path, *, skip: tuple[str, ...] = (),
                     extra: tuple[str, ...] = ()) -> Path:
    """A wheel-shaped zip holding the real tree's ``.py`` files, minus ``skip``.

    Built from the source files rather than hand-written stubs so the archive
    under test is the one the packaging rules would produce: same names, same
    nesting, same ``__init__.py`` positions.
    """
    with zipfile.ZipFile(path, "w") as zf:
        for init in sorted((ROOT / "super_agent").rglob("__init__.py")):
            if "__pycache__" in init.parts:
                continue
            rel = init.relative_to(ROOT).as_posix()
            if any(rel.startswith(f"super_agent/{s}/") or rel == f"super_agent/{s}/__init__.py"
                   for s in skip):
                continue
            for f in sorted(init.parent.glob("*.py")):
                zf.write(f, f.relative_to(ROOT).as_posix())
        for name in extra:
            zf.writestr(name, "x = 1\n")
    return path


class DiscoveryIsAutomatic(unittest.TestCase):
    """The declaration must be a rule, not a list of names."""

    def test_the_pyproject_uses_find_not_a_literal_package_list(self):
        text = PYPROJECT.read_text(encoding="utf-8")
        self.assertIn("[tool.setuptools.packages.find]", text,
                      "自动发现必须来自 [tool.setuptools.packages.find]；"
                      "手写 packages = [...] 会漏掉下一个子包")

    def test_every_source_package_is_declared(self):
        declared = set(_expanded_packages())
        missing = _source_package_names() - declared
        self.assertEqual(missing, set(), f"源码树有、配置未声明：{sorted(missing)}")

    def test_the_data_trees_are_shipped_and_the_private_roots_are_not(self):
        """P0-2: ``rules/`` and ``scripts/`` are resources, not importable packages."""
        declared = set(_expanded_packages())
        self.assertIn("rules", declared)
        self.assertIn("scripts", declared)
        for name in ("tests", "backup", "data", "state", "auth", "new_workbench"):
            self.assertNotIn(name, declared, f"{name}/ 不得进入 wheel")

    def test_no_package_is_declared_that_the_tree_does_not_have(self):
        """The code tree is exactly declared; ``rules``/``scripts`` are data (P0-2)."""
        declared = {n for n in _expanded_packages()
                    if n == "super_agent" or n.startswith("super_agent.")}
        extra = declared - _source_package_names()
        self.assertEqual(extra, set(), f"配置声明了不存在的包：{sorted(extra)}")

    def test_the_task_cards_named_subpackages_are_present(self):
        declared = set(_expanded_packages())
        for name in ("super_agent.engine_parts", "super_agent.github",
                     "super_agent.launcher_parts", "super_agent.decide_watch_parts",
                     "super_agent.wss_bus_parts", "super_agent.datasources",
                     "super_agent.runtimes", "super_agent.platform_parts.linux",
                     "super_agent.platform_parts.windows"):
            self.assertIn(name, declared)

    def test_runtime_roots_are_excluded(self):
        text = PYPROJECT.read_text(encoding="utf-8")
        for name in ("tests", "backup", "data", "state", "auth", "new_workbench"):
            self.assertIn(f'"{name}*"', text, f"{name}/ 必须显式排除")

    def test_the_shell_only_scripts_dir_is_not_a_package(self):
        """``super_agent/scripts`` has no ``__init__.py``; it is not a package.

        With PEP 420 discovery it would be shipped as one. The exclusion is
        explicit so the answer does not depend on the discovery mode.
        """
        self.assertNotIn("super_agent.scripts", _expanded_packages())


class TheCheckSeesABrokenArchive(unittest.TestCase):
    """A check that always answers "ok" is the defect it was written for."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_a_complete_archive_is_clean(self):
        wheel = _synthetic_wheel(self.dir / "good.whl")
        self.assertEqual(packaging_check.wheel_problems(wheel, ROOT), [])

    def test_a_deleted_package_is_reported_by_name(self):
        """The task card's counterexample: drop ``engine_parts/`` and go red."""
        wheel = _synthetic_wheel(self.dir / "broken.whl", skip=("engine_parts",))
        problems = packaging_check.wheel_problems(wheel, ROOT)
        self.assertTrue(any("super_agent.engine_parts" in p for p in problems), problems)

    def test_a_package_present_but_empty_is_reported(self):
        """An ``__init__.py`` alone is what the old wheel shipped."""
        wheel = _synthetic_wheel(self.dir / "hollow.whl")
        with zipfile.ZipFile(wheel) as zf:
            names = [n for n in zf.namelist()
                     if n.startswith("super_agent/engine_parts/")
                     and n != "super_agent/engine_parts/__init__.py"]
        trimmed = self.dir / "hollow2.whl"
        with zipfile.ZipFile(wheel) as src, zipfile.ZipFile(trimmed, "w") as dst:
            for name in src.namelist():
                if name in names:
                    continue
                dst.writestr(name, src.read(name))
        problems = packaging_check.wheel_problems(trimmed, ROOT)
        self.assertTrue(any("super_agent.engine_parts" in p and "缺模块" in p
                            for p in problems), problems)

    def test_runtime_content_in_the_archive_is_reported(self):
        wheel = _synthetic_wheel(self.dir / "dirty.whl",
                                 extra=("tests/test_leak.py", "data/ledger.jsonl",
                                        "new_workbench/config/agent.json"))
        problems = packaging_check.wheel_problems(wheel, ROOT)
        for prefix in ("tests/", "data/", "new_workbench/"):
            self.assertTrue(any(prefix in p for p in problems), problems)

    def test_the_tool_exits_nonzero_on_a_broken_archive(self):
        wheel = _synthetic_wheel(self.dir / "broken.whl", skip=("engine_parts",))
        rc = packaging_check.main(["--root", str(ROOT), "--wheel", str(wheel)])
        self.assertEqual(rc, 1)

    def test_the_tool_exits_zero_on_a_complete_archive(self):
        wheel = _synthetic_wheel(self.dir / "good.whl")
        self.assertEqual(
            packaging_check.main(["--root", str(ROOT), "--wheel", str(wheel)]), 0)


@unittest.skipUnless(os.environ.get("SAFKC_WHEEL_SMOKE") == "1",
                     "set SAFKC_WHEEL_SMOKE=1 to build and install a wheel")
class InstalledWheelImports(unittest.TestCase):
    """The task card's acceptance, end to end: build, install outside, import.

    Opt-in because it needs ``wheel`` and an index (``aiohttp`` is a runtime
    dependency), and because a build takes long enough that the default suite
    must not pay for it on every run.
    """

    def test_imports_resolve_from_the_installed_wheel(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wheel_dir = base / "dist"
            wheel_dir.mkdir()
            build = subprocess.run(
                [sys.executable, "-m", "pip", "wheel", "--no-deps",
                 "--no-build-isolation", "-w", str(wheel_dir), str(ROOT)],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(build.returncode, 0, build.stderr[-2000:])
            wheels = sorted(wheel_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1, wheels)

            venv = base / "venv"
            subprocess.run([sys.executable, "-m", "venv", str(venv)],
                           check=True, timeout=300)
            py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            install = subprocess.run(
                [str(py), "-m", "pip", "install", "-q", str(wheels[0])],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(install.returncode, 0, install.stderr[-2000:])

            # cwd is outside the source tree and no checkout is on the path: the
            # answer can only come from the installed copy.
            project = base / "project"
            project.mkdir()
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "SAFKC_CHECKOUT")}
            smoke = subprocess.run(
                [str(py), "-c",
                 "import super_agent.cli, super_agent.launcher, "
                 "super_agent.datasources, super_agent.runtimes; "
                 "import super_agent.engine_parts, super_agent.github; "
                 "print(super_agent.__file__)"],
                cwd=str(project), env=env, capture_output=True, text=True,
                timeout=300, check=False)
            self.assertEqual(smoke.returncode, 0, smoke.stderr[-2000:])
            self.assertNotIn(str(ROOT), smoke.stdout)


if __name__ == "__main__":
    unittest.main()
