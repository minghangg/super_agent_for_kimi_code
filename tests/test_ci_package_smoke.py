"""The CI workflow must keep the two things that already went wrong (P0-4).

Why a text check and not a YAML one
-----------------------------------
The subject is a workflow file, and the defects are statements that were
**absent**:

* the editable test job installed ``pytest`` and ``ruff`` but not
  ``setuptools``. ``tests/test_packaging_wheel.py`` asks the build backend what
  ``[tool.setuptools.packages.find]`` expands to, and Python 3.12's ``venv``
  no longer ships setuptools, so both rows failed with ``ModuleNotFoundError``
  while the declaration under test was correct;
* the non-editable job did not exist at all, so nothing measured the wheel --
  the shape in which ``engine_parts`` shipped empty (P0-1) and in which an
  installed package could not find ``rules/`` (P0-2).

Both are answerable by reading the file, and neither needs a YAML parser the
project does not depend on. This is deliberately not a test of GitHub's
semantics: it asserts that the statements a previous defect removed are
present, so removing them again is red instead of silently green.
"""
from __future__ import annotations

import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def _text() -> str:
    return CI.read_text(encoding="utf-8")


class TheTestEnvironmentCarriesTheBuildBackend(unittest.TestCase):
    """The packaging test imports setuptools; the job must install it."""

    def test_setuptools_is_installed_for_the_editable_run(self):
        # Comment lines carry `-e .` in prose, so they are not installs.
        installs = [line for line in _text().splitlines()
                    if line.strip().startswith("python -m pip install")
                    and "-e ." in line]
        self.assertTrue(installs, "找不到 editable 安装那一行")
        for line in installs:
            self.assertIn("setuptools", line,
                          f"editable 安装未含 setuptools：{line.strip()}")


class TheWheelIsMeasuredSomewhere(unittest.TestCase):
    """An editable install reads the source tree; it cannot answer packaging."""

    def test_a_non_editable_job_exists(self):
        self.assertIn("package-smoke:", _text())

    def test_the_wheel_is_built_from_the_commit_not_the_worktree(self):
        """`git archive HEAD` is the point: a stray `build/` must not pass."""
        text = _text()
        self.assertIn("git archive HEAD", text)
        self.assertIn("--wheel", text)

    def test_the_install_happens_outside_the_checkout(self):
        text = _text()
        self.assertIn("venv", text)
        self.assertIn("cd \"$TMP\"", text)

    def test_the_named_subpackages_are_imported(self):
        """P0-1's counterexample: a wheel without `engine_parts` must fail."""
        text = _text()
        for name in ("super_agent.engine_parts", "super_agent.github",
                     "super_agent.launcher_parts", "super_agent.decide_watch_parts",
                     "super_agent.wss_bus_parts", "super_agent.datasources",
                     "super_agent.runtimes"):
            self.assertIn(name, text, f"smoke 未导入 {name}")

    def test_the_shipped_trees_are_checked_against_git(self):
        """P0-2: the wheel must carry `rules/`+`scripts/`, identical to source."""
        text = _text()
        self.assertIn("package_resources", text)
        self.assertIn("launch_template", text)
        self.assertIn("sha256", text)


class TheRoundRunsInTheWorkbenchRoot(unittest.TestCase):
    """A root alone left the runtime in site-packages and still exited 0."""

    def test_observe_is_given_all_three_variables(self):
        text = _text()
        for name in ("SAFKC_WORKBENCH=", "SAFKC_AGENT_CONFIG=", "SAFKC_ALLOWLIST="):
            self.assertIn(name, text, f"smoke 未设置 {name}")

    def test_the_round_is_asserted_to_have_written_into_the_root(self):
        text = _text()
        self.assertIn("data/health.json", text)
        self.assertIn("observe 没有在", text)


if __name__ == "__main__":
    unittest.main()
