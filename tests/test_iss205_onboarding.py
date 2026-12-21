"""#205: a freshly built root must be the root the next command uses.

The failure this pins was measured on 2026-12-05: ``init`` printed one variable,
a newcomer followed it exactly, and ``doctor`` still described **this checkout**
(``config=…/new_workbench/config/agent.json``, ``allowlist=…/config/allowlist.json``).
Two of the three facts a shell needs were missing, and nothing said so.

Every case here goes through the production entry points (``cli.main`` for the
two commands, the module for the rule) because the defect was "the function is
right, the caller does not use it", which a unit test on the module alone cannot
catch.

Run: ``python -m pytest tests/test_iss205_onboarding.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

import subproc_text
from pathlib import Path

from super_agent import agent_config, cli, workbench_onboarding, workbench_root


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        self._saved = {k: os.environ.get(k) for k in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE,
            workbench_onboarding.ALLOWLIST_ENV)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def run_cli(self, argv):
        # #209 r3 class 2: `doctor` reads `bus.port` (default 58800). Name a
        # dead bus so the answer does not depend on whether this machine has a
        # live one; otherwise the same assertion passes on a laptop and fails
        # on a CI runner, which says nothing about the onboarding message.
        argv = list(argv)
        if argv and argv[0] == "doctor" and "--config" not in argv:
            cfg = self.root.parent / "dead-bus.json"
            cfg.write_text(json.dumps({"bus": subproc_text.DEAD_BUS}),
                           encoding="utf-8")
            argv = ["--config", str(cfg)] + argv
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def init(self):
        rc, out, _err = self.run_cli(["init", "--root", str(self.root)])
        self.assertEqual(rc, 0, out)
        return out


class InitPrintsAllThree(_Base):
    def test_the_next_step_names_only_the_root_it_owes(self):
        """#P1-1: one variable is the step; the other two are derived."""
        out = self.init()
        self.assertIn(workbench_root.WORKBENCH_ENV, out)
        self.assertNotIn(agent_config.ENV_FILE + "=", out)
        self.assertNotIn(workbench_onboarding.ALLOWLIST_ENV + "=", out)

    def test_the_values_point_inside_the_root_it_just_built(self):
        self.init()
        table = dict(workbench_onboarding.exports(self.root))
        expected = {
            workbench_root.WORKBENCH_ENV: self.root,
            agent_config.ENV_FILE: self.root / "config" / "agent.json",
            workbench_onboarding.ALLOWLIST_ENV: self.root / "allowlist.json",
        }
        for name, path in expected.items():
            self.assertEqual(Path(table[name]), Path(path).resolve(), name)
            self.assertTrue(Path(table[name]).exists(), f"{name} names nothing: {table[name]}")


class DoctorSaysWhenTheRootIsNotInUse(_Base):
    def test_a_root_alone_earns_a_warning(self):
        """#P1-1: a root alone is now *enough*, so no variable is owed."""
        self.init()
        os.environ[workbench_root.WORKBENCH_ENV] = str(self.root)
        rc, out, err = self.run_cli(["doctor", "--source", "none"])
        text = out + err
        self.assertNotIn("shell 还没指向它", text)
        self.assertIn("config=", text)
        self.assertIn(str(self.root), text)

    def test_all_three_set_earns_no_warning(self):
        self.init()
        os.environ[workbench_root.WORKBENCH_ENV] = str(self.root)
        os.environ[agent_config.ENV_FILE] = str(self.root / "config" / "agent.json")
        os.environ[workbench_onboarding.ALLOWLIST_ENV] = str(self.root / "allowlist.json")
        agent_config._reset_cache()
        _rc, out, err = self.run_cli(["doctor", "--source", "none"])
        self.assertNotIn("shell 还没指向它", out + err)

    def test_a_declared_allowlist_suppresses_that_one_line_only(self):
        """A deployment that named the file has answered it; do not nag."""
        self.init()
        cfg = self.root / "config" / "agent.json"
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        doc["github"] = {"allowlist_file": str(self.root / "allowlist.json")}
        cfg.write_text(json.dumps(doc), encoding="utf-8")
        owed = workbench_onboarding.missing(self.root, doc, environ={
            workbench_root.WORKBENCH_ENV: str(self.root),
            agent_config.ENV_FILE: str(cfg)})
        self.assertEqual(owed, [], owed)


class MissingIsAboutThisRootOnly(unittest.TestCase):
    def test_an_explicit_override_is_not_owed(self):
        """#P1-1: the two file variables are advanced overrides, never owed."""
        owed = workbench_onboarding.missing("/one", {"github": {}}, environ={
            workbench_root.WORKBENCH_ENV: "/one",
            agent_config.ENV_FILE: "/two/config/agent.json",
            workbench_onboarding.ALLOWLIST_ENV: "/one/allowlist.json"})
        self.assertEqual(owed, [], owed)

    def test_a_root_pointing_elsewhere_is_owed(self):
        owed = workbench_onboarding.missing("/one", {"github": {}}, environ={
            workbench_root.WORKBENCH_ENV: "/two"})
        self.assertEqual(owed, [workbench_root.WORKBENCH_ENV], owed)

    @unittest.skipUnless(
        os.name == "nt",
        "Windows-only subject: asserts that case and slash direction do not "
        "make a correct variable look missing. On POSIX paths are "
        "case-sensitive, so folding case there would be the bug, not the rule")
    def test_case_and_separators_do_not_make_a_false_alarm(self):
        """Windows is case-insensitive; a lowercase variable is still correct."""
        owed = workbench_onboarding.missing("d:/one", {"github": {}}, environ={
            workbench_root.WORKBENCH_ENV: "D:/ONE",
            agent_config.ENV_FILE: "D:/One/config/agent.json",
            workbench_onboarding.ALLOWLIST_ENV: "D:/one/ALLOWLIST.json"})
        self.assertEqual(owed, [], owed)


if __name__ == "__main__":
    unittest.main()
