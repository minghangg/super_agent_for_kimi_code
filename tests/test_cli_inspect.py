"""``cli inspect``: the read-only workbench view (#81 里程碑 1).

The command exists so the same service the future UI calls is reachable from a
shell today. What is worth pinning is the contract a script depends on:

* the **exit code** tells "resolved" from "resolved with something to read" from
  "nothing resolved" -- 0 / 1 / 2, the same split ``doctor`` uses;
* ``--json`` prints one object, parseable, with no secret in it;
* a missing root is rc=2 with the message on stderr and nothing on stdout, so a
  script that only checks rc does not read an empty report as success.

Run: ``python -m pytest tests/test_cli_inspect.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, cli, workbench_root, workbench_service


class _Cli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._saved = {k: os.environ.get(k) for k in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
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

    def run_cli(self, argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def workbench(self, name="wb") -> Path:
        root = self.root / name
        (root / "config").mkdir(parents=True)
        for extra in ("data", "handoff"):
            (root / extra).mkdir()
        (root / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1}), encoding="utf-8")
        return root


class InspectCommand(_Cli):
    def test_a_good_root_is_rc0(self):
        root = self.workbench()
        rc, out, _err = self.run_cli(["inspect", "--root", str(root)])
        self.assertEqual(rc, 0)
        self.assertIn("root=", out)
        self.assertIn("revision=", out)

    def test_no_root_is_rc2_and_says_why_on_stderr(self):
        rc, out, err = self.run_cli(["inspect"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("SAFKC_WORKBENCH", err)

    def test_a_warning_is_rc1_not_rc0(self):
        root = self.workbench()
        (root / "handoff").rmdir()
        rc, _out, err = self.run_cli(["inspect", "--root", str(root)])
        self.assertEqual(rc, 1)
        self.assertIn("WARN", err)

    def test_json_is_one_parseable_object(self):
        root = self.workbench()
        rc, out, _err = self.run_cli(["inspect", "--root", str(root), "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(out)
        self.assertEqual(doc["operation"], "inspect")
        self.assertTrue(doc["evidence"]["config_exists"])

    def test_json_carries_no_token_value(self):
        root = self.workbench()
        secret = "ghp_" + "y" * 30
        (root / "auth").mkdir()
        (root / "auth" / "github.env").write_text(f"GITHUB_TOKEN={secret}\n",
                                                  encoding="utf-8")
        _rc, out, _err = self.run_cli(["inspect", "--root", str(root), "--json"])
        self.assertNotIn(secret, out)

    def test_the_environment_variable_is_enough(self):
        root = self.workbench()
        os.environ[workbench_root.WORKBENCH_ENV] = str(root)
        rc, out, _err = self.run_cli(["inspect"])
        self.assertEqual(rc, 0)
        self.assertIn("source=env", out)

    def test_inspect_is_registered_with_the_common_options(self):
        # It shares ``_add_common``, so ``--config`` etc. parse without a
        # "unrecognized argument" and without a second option table.
        rc, _out, _err = self.run_cli(["inspect", "--config", "nonexistent.json",
                                       "--root", str(self.workbench())])
        self.assertEqual(rc, 0)


class InspectUsesTheService(_Cli):
    def test_the_command_calls_the_service_not_its_own_lookup(self):
        called = {}

        def fake(root=None, **kwargs):
            called["root"] = root
            return {"ok": True, "code": "ok", "operation": "inspect",
                    "operation_id": "x", "errors": [], "warnings": [],
                    "evidence": {"root": "/tmp/x", "root_source": "argument",
                                 "config_path": "/tmp/x/config/agent.json",
                                 "config_exists": True, "revision": "deadbeefcafe",
                                 "schema_version": 1, "dirs": {}, "projects": 0,
                                 "token": {"env": "GITHUB_TOKEN", "env_present": False,
                                           "file": "-", "file_bytes": 0,
                                           "configured": False}}}

        original = workbench_service.inspect
        workbench_service.inspect = fake
        try:
            rc, out, _err = self.run_cli(["inspect", "--root", "/tmp/x"])
        finally:
            workbench_service.inspect = original
        self.assertEqual(rc, 0)
        self.assertEqual(called["root"], "/tmp/x")
        self.assertIn("deadbeefcafe", out)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
