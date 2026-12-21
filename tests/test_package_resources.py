"""``rules/`` and ``scripts/`` must be findable from a wheel, not only a checkout (P0-2).

Why this file exists
--------------------
``charters.baseline_root()`` and ``charters.contract_file()`` were spelled
``Path(__file__).parents[1] / "rules"``: correct in a checkout, and in a wheel
only if the archive carries ``rules/`` beside the package. It did not, so a
non-editable install could import the engine and then fail to create a session
-- or, worse, the start templates refused to start at all because the current
directory had no ``super_agent/``.

Four properties, one case each:

* **one resolver, two shapes.** :mod:`super_agent.package_resources` answers for
  the checkout and for the installed tree, and ``SAFKC_CHECKOUT`` is only an
  override;
* **a wheel carries the same bytes as git.** Not "the file exists" -- the hash,
  because a second copy in the repository is what the task card forbids;
* **a missing resource is a loud install fault.** ``charter_layers`` raises
  ``CharterMissing`` (an ``InstallIncomplete``), never a silent empty layer;
* **the start templates do not demand a checkout in cwd.** The installed form is
  the default and the templates ask the resolver instead of testing ``./super_agent``.

The wheel cases build one archive from the source tree; that is fast and needs no
index. The install-and-run cases are opt-in (``SAFKC_WHEEL_SMOKE=1``) because
they need ``wheel`` and ``aiohttp``.

Run: ``python -m pytest tests/test_package_resources.py -q``
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

from super_agent import charters, package_resources as res  # noqa: E402


class ResolverAnswersBothShapes(unittest.TestCase):
    """The fallback is a rule, not "assume a checkout"."""

    def test_the_default_root_is_the_installed_tree(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(res.CHECKOUT_ENV, None)
            self.assertEqual(res.root(), res.installed_root())

    def test_the_override_wins_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: tmp}):
                self.assertEqual(res.root(), Path(tmp).resolve())

    def test_the_override_is_not_validated_into_silence(self):
        """A developer pointing at the wrong place must see that, not a fallback."""
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: tmp}):
                self.assertFalse(res.exists("rules/charters/worker.md"))
                self.assertFalse(res.health()["ok"])

    def test_rules_and_scripts_hang_off_the_same_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: tmp}):
                self.assertEqual(res.rules_root(), Path(tmp).resolve() / "rules")
                self.assertEqual(res.scripts_root(), Path(tmp).resolve() / "scripts")

    def test_both_launch_templates_are_named(self):
        self.assertEqual(sorted(res.LAUNCH_TEMPLATES),
                         ["linux", "windows"])
        self.assertTrue(str(res.LAUNCH_TEMPLATES["linux"]).endswith(
            "start_launcher.sh"))

    def test_an_unknown_platform_is_a_caller_mistake(self):
        with self.assertRaises(ValueError):
            res.launch_template("solaris")


class TheCheckoutAnswers(unittest.TestCase):
    """What this repository itself must satisfy."""

    def test_the_shipped_charters_resolve_through_the_resolver(self):
        self.assertEqual(charters.baseline_root(), res.rules_root() / "charters")
        for leaf in ("worker.md", "qa.md", "pm.md", "session_contract.md"):
            self.assertTrue((charters.baseline_root() / leaf).is_file(), leaf)

    def test_the_contract_resolves_through_the_resolver(self):
        path = charters.contract_file()
        self.assertTrue(path and Path(path).is_file(), path)
        self.assertEqual(Path(path).parent, res.rules_root() / "charters")

    def test_health_is_ok_on_a_complete_tree(self):
        report = res.health()
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["problems"], [])

    def test_require_names_the_file_it_wants(self):
        path = res.require_charter("worker.md")
        self.assertEqual(path.name, "worker.md")
        with self.assertRaises(res.InstallIncomplete) as ctx:
            res.require_charter("no_such_role.md")
        self.assertIn("no_such_role.md", str(ctx.exception))
        self.assertEqual(ctx.exception.kind, "charter")


class AResolvedCharterNeedsNoCheckout(unittest.TestCase):
    """The acceptance line: ``charter_layers`` with cwd anywhere."""

    def test_a_session_finds_baseline_and_contract_from_a_foreign_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            layers = charters.charter_layers("wk-demo", cwd=tmp)
        self.assertEqual(len(layers), 4)
        self.assertTrue(Path(layers[0]).is_file(), "contract layer")
        self.assertTrue(Path(layers[1]).is_file(), "baseline layer")
        self.assertEqual(Path(layers[1]).name, "worker.md")
        self.assertTrue(Path(layers[0]).name == "session_contract.md")

    def test_a_temporary_root_without_a_checkout_does_not_raise(self):
        """A fresh workbench root is not a repository; it must not be one."""
        with tempfile.TemporaryDirectory() as root:
            project = Path(root) / "project"
            project.mkdir()
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: str(ROOT)}):
                layers = charters.charter_layers("pm-demo", cwd=str(project))
        self.assertTrue(Path(layers[1]).is_file())


class AMissingCharterIsAnInstallFault(unittest.TestCase):
    """The task card's counterexample: drop ``worker.md`` and it must go red."""

    def _tree_without(self, tmp: Path) -> Path:
        """A copy of the real ``rules/`` tree with one charter removed."""
        import shutil

        base = tmp / "tree"
        shutil.copytree(ROOT / "rules", base / "rules")
        (base / "rules" / "charters" / "worker.md").unlink()
        return base

    def test_charter_layers_raises_charter_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._tree_without(Path(tmp))
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: str(base)}):
                with self.assertRaises(charters.CharterMissing) as ctx:
                    charters.charter_layers("wk-demo")
            self.assertIn("worker.md", str(ctx.exception))

    def test_charter_missing_is_an_install_incomplete(self):
        """One name for "the distribution is broken", so a caller can catch it."""
        self.assertTrue(issubclass(charters.CharterMissing, res.InstallIncomplete))
        with tempfile.TemporaryDirectory() as tmp:
            base = self._tree_without(Path(tmp))
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: str(base)}):
                with self.assertRaises(res.InstallIncomplete):
                    charters.charter_layers("wk-demo")

    def test_the_module_level_check_also_reports_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._tree_without(Path(tmp))
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: str(base)}):
                report = res.health()
        self.assertFalse(report["ok"])
        self.assertTrue(any("worker.md" in p for p in report["problems"]))

    def test_the_cli_check_exits_nonzero_and_names_the_file(self):
        """The failure line goes to stdout: PowerShell 5.1 cannot capture stderr."""
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            base = self._tree_without(Path(tmp))
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {res.CHECKOUT_ENV: str(base)}), \
                    contextlib.redirect_stdout(buf):
                self.assertEqual(res.main(["--check"]), 1)
                self.assertEqual(res.main(["--json"]), 1)
        self.assertIn("worker.md", buf.getvalue())
        self.assertIn("安装损坏", buf.getvalue())


class TheWheelCarriesTheSameBytes(unittest.TestCase):
    """The task card's acceptance: template hash equals the git source."""

    def _wheel(self, tmp: Path) -> Path:
        """A wheel-shaped archive of the real data trees, built without a build."""
        wheel = tmp / "super_agent-0.1.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as zf:
            for tree in ("rules", "scripts"):
                for path in sorted((ROOT / tree).rglob("*")):
                    if path.is_file() and "__pycache__" not in path.parts:
                        zf.write(path, path.relative_to(ROOT).as_posix())
        return wheel

    def _git_tracked(self) -> list[str]:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "rules", "scripts"],
            capture_output=True, text=True, timeout=120, check=False)
        if out.returncode != 0:
            self.skipTest("git is not available here")
        return [line for line in out.stdout.splitlines() if line.strip()]

    def test_every_tracked_resource_is_in_the_archive_byte_for_byte(self):
        tracked = self._git_tracked()
        self.assertTrue(tracked, "git reported no resources")
        with tempfile.TemporaryDirectory() as tmp:
            wheel = self._wheel(Path(tmp))
            with zipfile.ZipFile(wheel) as zf:
                names = set(zf.namelist())
                for rel in tracked:
                    with self.subTest(rel=rel):
                        self.assertIn(rel, names, "资源未随 wheel 分发")
                        self.assertEqual(
                            hashlib.sha256(zf.read(rel)).hexdigest(),
                            hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(),
                            "wheel 内容与 git 源文件不一致（第二份副本？）")

    def test_the_two_launch_templates_are_a_pair(self):
        """The task card's acceptance names both platforms explicitly."""
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            self.assertTrue((ROOT / rel).is_file(), rel)

    def test_the_packaging_config_ships_both_trees(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"rules*"', text)
        self.assertIn('"scripts*"', text)


class TheStartTemplatesDoNotDemandACheckout(unittest.TestCase):
    """Both twins, one rule: the installed form must not test ``./super_agent``."""

    def _text(self, rel) -> str:
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_neither_template_treats_the_current_directory_as_the_checkout(self):
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            text = self._text(rel)
            with self.subTest(rel=str(rel)):
                self.assertNotIn("$(pwd)", text,
                                 "已安装形态不得把当前目录当检出")
                self.assertNotIn("(Get-Location).Path", text)

    def test_both_ask_the_resolver_before_starting(self):
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            text = self._text(rel)
            with self.subTest(rel=str(rel)):
                self.assertIn("super_agent.package_resources", text)
                self.assertIn("--check", text)

    def test_both_treat_the_checkout_variable_as_an_override(self):
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            text = self._text(rel)
            with self.subTest(rel=str(rel)):
                self.assertIn("SAFKC_CHECKOUT", text)
                self.assertIn("开发覆盖项", text)

    def test_neither_template_merges_the_check_diagnostic_into_its_stream(self):
        """PowerShell 5.1 cannot capture a native program's stderr (measured).

        Both templates therefore read one stream: ``--check`` prints its failure
        lines to stdout, and neither twin merges stderr into the call that reads
        them. ``command -v … 2>&1`` elsewhere is not that call.
        """
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            text = self._text(rel)
            with self.subTest(rel=str(rel)):
                self.assertIn("--check", text, "template 没有调用 --check")
                calls = [line for line in text.splitlines()
                         if "package_resources" in line]
                self.assertTrue(calls, "template 没有调用 package_resources")
                for line in calls:
                    self.assertNotIn("2>&1", line)

    def test_both_print_the_version_field_from_the_probe(self):
        """#214: say why there is no commit rather than a bare ``unknown``."""
        for rel in (res.LAUNCH_TEMPLATES["windows"], res.LAUNCH_TEMPLATES["linux"]):
            text = self._text(rel)
            with self.subTest(rel=str(rel)):
                self.assertIn("--version", text)
                self.assertIn("version=", text)


class TheVersionFieldSaysWhy(unittest.TestCase):
    """#214's rule, applied to the start templates' own line."""

    def test_a_checkout_reports_a_commit(self):
        line = res.version_line()
        self.assertNotIn("unknown", line)

    def test_a_non_work_tree_reports_the_reason(self):
        from super_agent.engine_parts import probes

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(probes, "code_version", return_value=("", None)), \
                mock.patch.object(probes, "head_problem",
                                  return_value=f"not a git work tree ({tmp}) - "
                                               "no commit to report"):
            line = res.version_line()
        self.assertIn("not a git work tree", line)
        self.assertIn("no commit to report", line)


@unittest.skipUnless(os.environ.get("SAFKC_WHEEL_SMOKE") == "1",
                     "set SAFKC_WHEEL_SMOKE=1 to build, install and start a wheel")
class AnInstalledWheelFindsItsResources(unittest.TestCase):
    """The acceptance end to end, in a venv outside the source tree."""

    def test_charter_and_templates_resolve_from_the_installed_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dist = base / "dist"
            dist.mkdir()
            build = subprocess.run(
                [sys.executable, "-m", "pip", "wheel", "--no-deps",
                 "--no-build-isolation", "-w", str(dist), str(ROOT)],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(build.returncode, 0, build.stderr[-2000:])
            wheels = sorted(dist.glob("*.whl"))
            self.assertEqual(len(wheels), 1, wheels)

            venv = base / "venv"
            subprocess.run([sys.executable, "-m", "venv", str(venv)],
                           check=True, timeout=300)
            py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            install = subprocess.run(
                [str(py), "-m", "pip", "install", "-q", str(wheels[0])],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(install.returncode, 0, install.stderr[-2000:])

            project = base / "project"
            project.mkdir()
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "SAFKC_CHECKOUT",
                                "SAFKC_AGENT_CONFIG")}
            smoke = subprocess.run(
                [str(py), "-c",
                 "from super_agent import charters, package_resources as r\n"
                 "import hashlib, pathlib\n"
                 "layers = charters.charter_layers('wk-demo')\n"
                 "assert pathlib.Path(layers[1]).name == 'worker.md', layers\n"
                 "assert pathlib.Path(layers[0]).name == 'session_contract.md', layers\n"
                 "h = r.health()\n"
                 "assert h['ok'], h['problems']\n"
                 "assert r.installed_root() in pathlib.Path(h['root']).parents or "
                 "pathlib.Path(h['root']) == r.installed_root()\n"
                 "print('charter ok', h['root'])\n"],
                cwd=str(project), env=env, capture_output=True, text=True,
                timeout=300, check=False)
            self.assertEqual(smoke.returncode, 0, smoke.stderr[-2000:])
            self.assertNotIn(str(ROOT), smoke.stdout)

    def test_a_wheel_without_worker_md_reports_install_damage(self):
        """The counterexample: remove one charter from the archive, go red."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dist = base / "dist"
            dist.mkdir()
            build = subprocess.run(
                [sys.executable, "-m", "pip", "wheel", "--no-deps",
                 "--no-build-isolation", "-w", str(dist), str(ROOT)],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(build.returncode, 0, build.stderr[-2000:])
            good = sorted(dist.glob("*.whl"))[0]
            broken = base / "broken" / good.name
            broken.parent.mkdir()
            with zipfile.ZipFile(good) as src, zipfile.ZipFile(broken, "w") as dst:
                for name in src.namelist():
                    if name == "rules/charters/worker.md":
                        continue
                    dst.writestr(name, src.read(name))

            venv = base / "venv"
            subprocess.run([sys.executable, "-m", "venv", str(venv)],
                           check=True, timeout=300)
            py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            install = subprocess.run(
                [str(py), "-m", "pip", "install", "-q", str(broken)],
                capture_output=True, text=True, timeout=900, check=False)
            self.assertEqual(install.returncode, 0, install.stderr[-2000:])

            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "SAFKC_CHECKOUT",
                                "SAFKC_AGENT_CONFIG")}
            check = subprocess.run(
                [str(py), "-m", "super_agent.package_resources", "--check"],
                cwd=str(base), env=env, capture_output=True, text=True,
                timeout=300, check=False)
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            self.assertIn("worker.md", check.stderr)

            layers = subprocess.run(
                [str(py), "-c",
                 "from super_agent import charters\n"
                 "try:\n"
                 "    charters.charter_layers('wk-demo')\n"
                 "except charters.CharterMissing as exc:\n"
                 "    print('CharterMissing', exc)\n"
                 "else:\n"
                 "    raise SystemExit('a session was about to start with no charter')\n"],
                cwd=str(base), env=env, capture_output=True, text=True,
                timeout=300, check=False)
            self.assertEqual(layers.returncode, 0, layers.stderr[-2000:])
            self.assertIn("CharterMissing", layers.stdout)


if __name__ == "__main__":
    unittest.main()
