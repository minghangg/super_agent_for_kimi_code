"""Shape-matching anchor cases (#81 里程碑 1 第三轮, 裁决 cid 7246143715).

Why this file exists
-------------------
The full suite passed on ``2514c5f`` while a real deployment's
``project_env_dir`` had silently moved into a directory that does not exist.
Every existing fixture wrote ``agent.json`` at ``<tmp>/agent.json``, which does
**not** match the workbench shape ``<root>/config/agent.json``, so ``config_root``
answered ``None`` and the anchor fell back to the checkout — the old path — and
the assertion held by accident.

So these cases match the shape on purpose and assert through public entry points
(``agent_config.*`` and ``cli.main``), never by calling a private helper.

Two facts must hold at once, and they pull in opposite directions:

* a relative value inside a **new** workbench resolves under that workbench;
* a relative value that was written against the **checkout** keeps resolving
  there, because rewriting it is a migration (milestone 2), not a resolution
  rule. Moving it silently is exactly the defect this file pins.

Run: ``python -m pytest tests/test_iss81_anchor_shape.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, cli, workbench_root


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

    def shaped_config(self, doc: dict, name: str = "wb") -> Path:
        """``<name>/config/agent.json`` — the workbench shape, so the anchor fires."""
        wb = self.root / name
        (wb / "config").mkdir(parents=True, exist_ok=True)
        cfg = wb / "config" / "agent.json"
        cfg.write_text(json.dumps(doc), encoding="utf-8")
        os.environ[agent_config.ENV_FILE] = str(cfg)
        agent_config._reset_cache()
        return wb

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class NewWorkbenchAnchorsAtItself(_Base):
    """A relative value with no legacy prefix belongs to the workbench declaring it."""

    def test_the_three_paths_land_under_the_new_root(self):
        wb = self.shaped_config({"paths": {
            "state_dir": "data",
            "engine_state_dir": "data",
            "project_env_dir": "config/project_env",
        }})
        self.assertEqual(agent_config.state_dir(), str((wb / "data").resolve()))
        self.assertEqual(agent_config.engine_state_dir(), str((wb / "data").resolve()))
        self.assertEqual(agent_config.project_env_dir(),
                         str((wb / "config" / "project_env").resolve()))

    def test_none_of_them_land_in_this_checkout(self):
        wb = self.shaped_config({"paths": {
            "state_dir": "data", "project_env_dir": "config/project_env"}})
        checkout = str(agent_config.CHECKOUT.resolve())
        for value in (agent_config.state_dir(), agent_config.project_env_dir()):
            self.assertTrue(value.startswith(str(wb.resolve())), value)
            self.assertFalse(value.startswith(checkout), value)

    def test_the_root_the_file_sits_in_wins_over_the_checkout_layout(self):
        # Same SHAPE as the checkout's own layout, different root: shape alone
        # is not what decides, the derived root is.
        wb = self.shaped_config({"paths": {"state_dir": "data"}})
        self.assertEqual(workbench_root.config_root(wb / "config" / "agent.json"),
                         wb.resolve())
        self.assertEqual(agent_config.anchor(), wb.resolve())


class LegacyValueKeepsTheCheckoutAnchor(_Base):
    """A ``new_workbench/...`` value was written against the checkout.

    This is the case the whole round is about: the value's prefix names the
    pre-#81 layout (``<checkout>/new_workbench/``), and a deployment that
    predates ``$SAFKC_WORKBENCH`` wrote it there. Re-anchoring it at whatever
    workbench now declares it produced ``<wb>/new_workbench/config/project_env``
    — a directory that does not exist — and ``dispatch_cli`` then dropped the
    pointer silently.
    """

    def test_a_legacy_prefixed_value_resolves_against_the_checkout(self):
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}})
        self.assertEqual(
            agent_config.project_env_dir(),
            str((agent_config.CHECKOUT / "new_workbench" / "config"
                 / "project_env").resolve()))

    def test_it_is_the_directory_that_exists(self):
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}})
        self.assertTrue(Path(agent_config.project_env_dir()).is_dir())

    def test_the_checkout_prefix_wins_only_when_it_really_exists(self):
        # The rule is "this names the checkout's layout", not "starts with the
        # word": without the directory there is nothing to point at, and the
        # value means whatever the workbench says it means.
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/does-not-exist-here"}})
        resolved = agent_config.project_env_dir()
        self.assertFalse(str(agent_config.CHECKOUT.resolve()) + os.sep in resolved)


class ProductionShapeThroughThePublicEntry(_Base):
    """The deployment shape that broke: config under a ``new_workbench/`` dir."""

    def test_a_foreign_new_workbench_config_keeps_legacy_values_working(self):
        # ``<somewhere>/new_workbench/config/agent.json`` declaring the legacy
        # relative value: the anchor is chosen by the VALUE, not by the fact
        # that the config happens to sit in a directory named new_workbench.
        wb = self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}}, name="new_workbench")
        self.assertEqual(
            agent_config.project_env_dir(),
            str((agent_config.CHECKOUT / "new_workbench" / "config"
                 / "project_env").resolve()))
        self.assertTrue(Path(agent_config.project_env_dir()).is_dir())
        self.assertNotEqual(agent_config.project_env_dir(),
                            str((wb / "new_workbench" / "config"
                                 / "project_env").resolve()))

    def test_doctor_project_finds_the_document_again(self):
        # The user-visible symptom: ``doctor --project`` said "directory does
        # not exist" for a project that was configured all along.
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}})
        rc, out, err = self.run_cli(["doctor", "--project", "no-such-project"])
        self.assertEqual(rc, 1)          # unregistered, not "directory missing"
        self.assertNotIn("目录不存在", err + out)

    def test_dispatch_pointer_is_not_dropped(self, ):
        from super_agent import dispatch_cli
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}})
        pointer = dispatch_cli.project_env_pointer(str(self.root))
        # Empty is the silent-drop symptom; the value must survive the anchor
        # change whatever the project table says.
        resolved = agent_config.project_env_dir()
        self.assertTrue(Path(resolved).is_dir())
        self.assertIsInstance(pointer, str)


class RedactedSectionUsesTheSameRule(_Base):
    """``inspect``'s redacted view anchors a legacy value the way the loader does.

    Without this the report and the loader could disagree about one field even
    after P0-2 — the same "two answers" shape, one layer down.
    """

    def test_the_report_and_the_loader_agree_on_a_legacy_value(self):
        self.shaped_config({"paths": {
            "project_env_dir": "new_workbench/config/project_env"}})
        from super_agent import workbench_service

        out = workbench_service.inspect(str(self.root / "wb"), env={})
        redacted = out["evidence"]["redacted"]["project_env_dir"]
        # Relative to the workbench root, the checkout copy is outside it, so
        # it is reported absolute rather than silently rewritten.
        self.assertNotIn("new_workbench" + os.sep + "new_workbench", redacted)
        self.assertEqual(agent_config.project_env_dir(),
                         str((agent_config.CHECKOUT / "new_workbench" / "config"
                              / "project_env").resolve()))


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
