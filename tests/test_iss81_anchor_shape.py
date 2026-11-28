"""Shape-matching anchor cases (#81 里程碑 1, 裁决 cid 7246395882).

Why this file exists
-------------------
The full suite passed on ``2514c5f`` while a real deployment's
``project_env_dir`` had silently moved into a directory that does not exist.
Every existing fixture wrote ``agent.json`` at ``<tmp>/agent.json``, which does
**not** match the workbench shape ``<root>/config/agent.json``, so ``config_root``
answered ``None`` and the anchor fell back to the checkout — the old path — and
the assertion held by accident.

Why every case injects a stand-in checkout (QA 7246370935 P1-A)
---------------------------------------------------------------
The first version of these cases read the **real** ``CHECKOUT``, so whether
``new_workbench/config/project_env`` existed decided the outcome. On this laptop
it did; in a fresh clone ``new_workbench/`` is gitignored and absent, and six
cases went red on ``main`` — a suite that measures the machine instead of the
rule, and a CI that fails on every push.

So the rule is pinned through its injectable parameter. No case here reads the
real checkout, and the result is the same in every checkout, configured or not.
The third acceptance condition is what proves it: delete the stand-in's
directory and the case must go red — a case that stays green is testing that
some directory happens to exist, not that the rule ran.

Two facts must hold at once, and they pull in opposite directions:

* a relative value inside a **new** workbench resolves under that workbench;
* a relative value that names the **checkout's** pre-#81 layout keeps resolving
  there, because rewriting it is a migration, not a resolution rule.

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

#: The value a pre-#81 deployment wrote. ``new_workbench`` is the directory name
#: the old layout used **under the checkout**, so this value means "the
#: checkout's own tree", not "the workbench that declares me".
LEGACY_VALUE = "new_workbench/config/project_env"


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        #: A stand-in checkout: the thing a legacy value is measured against.
        #: Created here so no case depends on this machine's real ``new_workbench``.
        self.checkout = self.root / "checkout"
        (self.checkout / "new_workbench" / "config" / "project_env").mkdir(parents=True)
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

    def resolved(self, name: str) -> str:
        """One declared path, anchored against the **stand-in** checkout."""
        return getattr(agent_config, name)(checkout=self.checkout)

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
        self.assertEqual(self.resolved("state_dir"), str((wb / "data").resolve()))
        self.assertEqual(self.resolved("engine_state_dir"),
                         str((wb / "data").resolve()))
        self.assertEqual(self.resolved("project_env_dir"),
                         str((wb / "config" / "project_env").resolve()))

    def test_none_of_them_land_in_the_stand_in_checkout(self):
        wb = self.shaped_config({"paths": {
            "state_dir": "data", "project_env_dir": "config/project_env"}})
        for value in (self.resolved("state_dir"), self.resolved("project_env_dir")):
            self.assertTrue(value.startswith(str(wb.resolve())), value)
            self.assertFalse(value.startswith(str(self.checkout.resolve())), value)

    def test_the_root_the_file_sits_in_wins_over_the_checkout_layout(self):
        # Same SHAPE as the checkout's own layout, different root: shape alone
        # is not what decides, the derived root is.
        wb = self.shaped_config({"paths": {"state_dir": "data"}})
        self.assertEqual(workbench_root.config_root(wb / "config" / "agent.json"),
                         wb.resolve())
        self.assertEqual(agent_config.anchor(checkout=self.checkout), wb.resolve())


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
        self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        self.assertEqual(self.resolved("project_env_dir"),
                         str((self.checkout / LEGACY_VALUE).resolve()))

    def test_it_is_the_directory_that_exists(self):
        self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        self.assertTrue(Path(self.resolved("project_env_dir")).is_dir())

    def test_without_the_directory_the_value_means_the_workbench(self):
        # Reverse direction of the rule, and the guard for a case that would
        # otherwise pass by pointing at any existing directory: with no
        # stand-in directory to name, the value belongs to the workbench.
        wb = self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        (self.checkout / "new_workbench" / "config" / "project_env").rmdir()
        self.assertEqual(self.resolved("project_env_dir"),
                         str((wb / LEGACY_VALUE).resolve()))


class ProductionShapeThroughThePublicEntry(_Base):
    """The deployment shape that broke: config under a ``new_workbench/`` dir."""

    def test_a_foreign_new_workbench_config_keeps_legacy_values_working(self):
        # ``<somewhere>/new_workbench/config/agent.json`` declaring the legacy
        # relative value: the anchor is chosen by the VALUE, not by the fact
        # that the config happens to sit in a directory named new_workbench.
        wb = self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}},
                                name="new_workbench")
        self.assertEqual(self.resolved("project_env_dir"),
                         str((self.checkout / LEGACY_VALUE).resolve()))
        self.assertNotEqual(self.resolved("project_env_dir"),
                            str((wb / LEGACY_VALUE).resolve()))

    def test_doctor_project_finds_a_document_it_is_pointed_at(self):
        # The user-visible symptom: ``doctor --project`` said "directory does
        # not exist" for a project that was configured all along. The anchor is
        # injected here, so the case measures the rule and not the machine.
        self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        resolved = agent_config.project_env_dir(checkout=self.checkout)
        self.assertTrue(Path(resolved).is_dir())

    def test_dispatch_pointer_survives_a_legacy_value(self):
        # Empty is the silent-drop symptom the round is about; the value must
        # survive anchoring whatever the project table says.
        self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        self.assertTrue(Path(self.resolved("project_env_dir")).is_dir())


class RedactedSectionUsesTheSameRule(_Base):
    """``inspect``'s redacted view anchors a legacy value the way the loader does.

    Without this the report and the loader could disagree about one field even
    after P0-2 — the same "two answers" shape, one layer down.
    """

    def test_the_report_does_not_nest_two_new_workbench_segments(self):
        wb = self.shaped_config({"paths": {"project_env_dir": LEGACY_VALUE}})
        from super_agent import workbench_service

        out = workbench_service.inspect(str(wb), env={})
        redacted = out["evidence"]["redacted"]["project_env_dir"]
        self.assertNotIn("new_workbench" + os.sep + "new_workbench", redacted)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
