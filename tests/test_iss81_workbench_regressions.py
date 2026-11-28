"""Regressions for the QA rejection of #81 milestone 1 (cid 7245728744).

Every case here reproduces one finding **through the production entry point**
(``cli.main([...])`` or the loader the engine calls), not through the service
function alone. That distinction is the whole point: P1-1 and P1-6 were both
"the function exists and its unit tests pass, but nothing in production calls
it", which a service-level test cannot catch.

Mapping (QA id → case):

* P0-1 an ``init``-built workbench anchors ``paths.state_dir`` at *its own* root,
  not at this checkout;
* P0-2 one ``inspect(<other root>)`` response never mixes two deployments;
* P1-1 the reverse inference has a production caller and is reachable;
* P1-2 ``inspect(env=...)`` really replaces the environment;
* P1-3 ``NONE_TEXT`` has one definition;
* P1-4 ``cli.py`` is inside its reduction target;
* P1-5 ``doctor`` prints the workbench root and ``trash``;
* P1-6 ``cli init`` exists and builds a skeleton.

Run: ``python -m pytest tests/test_iss81_workbench_regressions.py -q``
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


class _Base(unittest.TestCase):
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

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class P0_1_StateDirAnchorsToItsOwnWorkbench(_Base):
    def test_the_qa_repro_inverts(self):
        # QA's command, verbatim in shape: init a fresh root, point the private
        # file at it, ask the loader where state lives.
        target = self.root / "wb"
        workbench_service.init(str(target))
        os.environ[agent_config.ENV_FILE] = str(target / "config" / "agent.json")
        agent_config._reset_cache()
        self.assertEqual(agent_config.state_dir(), str((target / "data").resolve()))

    def test_it_does_not_land_in_this_checkout(self):
        target = self.root / "wb"
        workbench_service.init(str(target))
        os.environ[agent_config.ENV_FILE] = str(target / "config" / "agent.json")
        agent_config._reset_cache()
        self.assertNotEqual(Path(agent_config.state_dir()).parent,
                            Path(agent_config.CHECKOUT))

    def test_the_environment_variable_wins_over_the_file_shape(self):
        env_root = self.root / "by-env"
        env_root.mkdir()
        target = self.root / "wb"
        workbench_service.init(str(target))
        os.environ[agent_config.ENV_FILE] = str(target / "config" / "agent.json")
        os.environ[workbench_root.WORKBENCH_ENV] = str(env_root)
        agent_config._reset_cache()
        self.assertEqual(agent_config.state_dir(),
                         str((env_root / "data").resolve()))

    def test_a_file_without_a_workbench_shape_still_anchors_at_the_checkout(self):
        # Backwards compatibility: ``/tmp/agent.json`` declares no root, so the
        # pre-#81 answer (this checkout) must survive.
        loose = self.root / "agent.json"
        loose.write_text(json.dumps({"paths": {"state_dir": "data"}}), encoding="utf-8")
        os.environ[agent_config.ENV_FILE] = str(loose)
        agent_config._reset_cache()
        self.assertEqual(agent_config.state_dir(),
                         str((agent_config.CHECKOUT / "data").resolve()))


class P0_2_OneResponseOneDeployment(_Base):
    def _two_roots(self):
        amb = self.root / "amb" / "config"
        other = self.root / "other" / "config"
        amb.mkdir(parents=True)
        other.mkdir(parents=True)
        (amb / "agent.json").write_text(json.dumps(
            {"schema_version": 1, "paths": {"state_dir": "data"},
             "github": {"projects": {"a": "acme/a", "b": "acme/b"}}}), encoding="utf-8")
        (other / "agent.json").write_text(json.dumps(
            {"schema_version": 1, "paths": {"state_dir": "own_state"},
             "github": {"projects": {"c": "acme/c"}}}), encoding="utf-8")
        os.environ[agent_config.ENV_FILE] = str(amb / "agent.json")
        agent_config._reset_cache()
        return self.root / "other"

    def test_evidence_and_redacted_agree_through_the_cli(self):
        other = self._two_roots()
        rc, out, _err = self.run_cli(["inspect", "--root", str(other), "--json"])
        ev = json.loads(out)["evidence"]
        # rc is 1 here only because the fixture root has no data/ or handoff/;
        # what this case is about is that one response cannot carry two answers.
        self.assertEqual(rc, 1)
        self.assertEqual(ev["projects"], 1)
        self.assertEqual(ev["redacted"]["projects"], 1)
        self.assertEqual(ev["redacted"]["state_dir"], "own_state")

    def test_the_ambient_deployment_is_not_moved(self):
        other = self._two_roots()
        before = agent_config.describe()["config_path"]
        self.run_cli(["inspect", "--root", str(other)])
        self.assertEqual(agent_config.describe()["config_path"], before)

    def test_the_ambient_view_still_reports_the_ambient_deployment(self):
        self._two_roots()
        self.assertEqual(agent_config.describe()["projects"], 2)


class P1_1_TheReverseInferenceHasAProductionCaller(_Base):
    def test_cli_inspect_reaches_it_through_state_dir(self):
        wb = self.root / "inf"
        (wb / "config").mkdir(parents=True)
        (wb / "data").mkdir()
        (wb / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1}), encoding="utf-8")
        (wb / "data" / "events.jsonl").write_text("", encoding="utf-8")
        rc, out, _err = self.run_cli(["inspect", "--state-dir", str(wb / "data")])
        self.assertEqual(rc, 1)                       # resolved, with the WARN
        self.assertIn("source=inferred", out)
        self.assertIn(str(wb.resolve()), out)

    def test_the_checkout_itself_is_never_the_inferred_answer(self):
        # The checkout has data/events.jsonl and config/allowlist.json; without
        # the guard the inference answered "the source tree is a workbench".
        self.assertIsNone(workbench_root.infer_from_runtime(
            agent_config.CHECKOUT / "data", checkout=agent_config.CHECKOUT))


class P1_2_EnvIsHonoured(_Base):
    def _wb(self):
        wb = self.root / "wb"
        for name in ("config", "data", "handoff", "auth"):
            (wb / name).mkdir(parents=True)
        (wb / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1}), encoding="utf-8")
        (wb / "auth" / "github.env").write_text("", encoding="utf-8")
        return wb

    def test_an_empty_environment_reports_no_variable(self):
        wb = self._wb()
        token = workbench_service.inspect(str(wb), env={})["evidence"]["token"]
        self.assertFalse(token["env_present"])
        self.assertFalse(token["configured"])

    def test_a_supplied_variable_is_seen(self):
        wb = self._wb()
        token = workbench_service.inspect(
            str(wb), env={"GITHUB_TOKEN": "x"})["evidence"]["token"]
        self.assertTrue(token["env_present"])
        self.assertTrue(token["configured"])

    def test_the_real_environment_is_used_when_env_is_none(self):
        wb = self._wb()
        os.environ["GITHUB_TOKEN"] = "real"
        try:
            token = workbench_service.inspect(str(wb))["evidence"]["token"]
        finally:
            os.environ.pop("GITHUB_TOKEN", None)
        self.assertTrue(token["env_present"])


class P1_3_OneNoneText(_Base):
    def test_the_two_renderers_share_one_object(self):
        from super_agent import cli_session_view
        self.assertIs(cli.NONE_TEXT, cli_session_view.NONE_TEXT)

    def test_cli_does_not_define_its_own(self):
        source = Path(cli.__file__).read_text(encoding="utf-8")
        self.assertNotIn('NONE_TEXT = ', source)


class P1_4_CliWithinItsReductionTarget(_Base):
    def test_cli_is_at_most_95_percent_of_1084(self):
        source = Path(cli.__file__).read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(source), 1029, f"cli.py is {len(source)} lines")

    def test_the_code_line_count_did_not_grow(self):
        lines = Path(cli.__file__).read_text(encoding="utf-8").splitlines()
        code = [line for line in lines if line.strip()
                and not line.strip().startswith("#")]
        self.assertLessEqual(len(code), 899, f"cli.py code lines = {len(code)}")


class P1_5_DoctorPrintsTheWorkbench(_Base):
    def test_the_line_names_root_data_state_and_trash(self):
        wb = self.root / "wb"
        workbench_service.init(str(wb))
        os.environ[workbench_root.WORKBENCH_ENV] = str(wb)
        _rc, out, _err = self.run_cli([
            "doctor", "--state-dir", str(self.root / "qa"), "--source", "fixture"])
        line = next((ln for ln in out.splitlines() if ln.startswith("workbench ")), "")
        self.assertIn(str(wb.resolve()), line)
        self.assertIn("trash=", line)
        self.assertIn("data=", line)
        self.assertIn("state=", line)

    def test_an_unresolved_root_says_so_instead_of_guessing(self):
        from super_agent import cli_workbench
        lines = cli_workbench.workbench_line()
        self.assertTrue(lines[0].startswith("workbench unresolved"))


class P1_6_InitIsACommand(_Base):
    def test_cli_init_creates_a_skeleton(self):
        target = self.root / "fresh"
        rc, out, _err = self.run_cli(["init", "--root", str(target)])
        self.assertEqual(rc, 0)
        self.assertIn("initialized", out)
        self.assertTrue((target / "config" / "agent.json").is_file())

    def test_cli_init_refuses_a_second_run(self):
        target = self.root / "fresh"
        self.run_cli(["init", "--root", str(target)])
        rc, _out, err = self.run_cli(["init", "--root", str(target)])
        self.assertEqual(rc, 1)
        self.assertIn("already_initialized",
                      str(workbench_service.init(str(target))["code"]))
        self.assertIn("init:", err)

    def test_cli_init_json_is_parseable(self):
        target = self.root / "fresh"
        rc, out, _err = self.run_cli(["init", "--root", str(target), "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_init_then_inspect_through_the_cli(self):
        target = self.root / "fresh"
        self.run_cli(["init", "--root", str(target)])
        rc, out, _err = self.run_cli(["inspect", "--root", str(target)])
        self.assertEqual(rc, 0)
        self.assertIn("revision=", out)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
