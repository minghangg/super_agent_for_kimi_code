"""#147: one workbench root, `$SAFKC_WORKBENCH` first, the old key second.

The ticket is a naming migration, and a naming migration fails in three ways
that a reading of the diff cannot catch:

* **the ordering flips**, so an operator who sets the variable and edits the old
  key sees the wrong one win;
* **the old key stops working**, which silently breaks every deployment that has
  not migrated — the exact population the compatibility layer exists for;
* **the word leaks back into a message**, and a new deployment is told to
  configure a key named after a workbench it has never heard of.

Each class below is one of those, plus the three greps the issue publishes as
its own criteria, executed here so a regression fails a test instead of a review.

Run: ``python -m pytest tests/test_iss147_root.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import agent_config, autostart, brief, workbench_root

import pytest

#: The files the issue names as the ones that must stop reading the key directly.
PACKAGE = Path(workbench_root.__file__).parent


class _Base(unittest.TestCase):
    """Isolated private file, isolated environment, isolated caches."""

    ENV_KEYS = (agent_config.ENV_FILE, "SAFKC_WORKBENCH")

    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in self.ENV_KEYS}
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name in ("env-wb", "legacy-wb"):
            (self.root / name).mkdir()
        agent_config._reset_cache()

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def write(self, doc) -> Path:
        path = self.root / "agent.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        os.environ[agent_config.ENV_FILE] = str(path)
        agent_config._reset_cache()
        return path

    def env(self, value: str | None) -> None:
        if value is None:
            os.environ.pop("SAFKC_WORKBENCH", None)
        else:
            os.environ["SAFKC_WORKBENCH"] = value
        agent_config._reset_cache()

    def call(self, fn) -> tuple[object, str]:
        """``(result, stderr)`` — the WARN is the half that carries the meaning."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = fn()
        return result, err.getvalue()


class Ordering(_Base):
    """判据 1: the variable wins, and says so when the old key disagrees."""

    def test_the_variable_wins_when_both_are_set(self) -> None:
        env_wb, legacy_wb = self.root / "env-wb", self.root / "legacy-wb"
        self.write({"engine": {"lwa_root": str(legacy_wb)}})
        self.env(str(env_wb))
        root, stderr = self.call(agent_config.lwa_root)
        self.assertEqual(Path(root), env_wb.resolve())
        self.assertIn("SAFKC_WORKBENCH", stderr)

    def test_the_shadowed_old_key_is_named_in_the_warning(self) -> None:
        """Silence here looks like agreement: a reader edits the old key, sees
        no change, and has no way to learn which of the two answered."""
        self.write({"engine": {"lwa_root": str(self.root / "legacy-wb")}})
        self.env(str(self.root / "env-wb"))
        _root, stderr = self.call(agent_config.lwa_root)
        self.assertIn("legacy-wb", stderr)
        self.assertIn("被忽略", stderr)

    def test_agreement_is_not_a_warning(self) -> None:
        """Both layers naming one directory is a migrated deployment, not a fault."""
        same = str((self.root / "env-wb").resolve())
        self.write({"engine": {"lwa_root": same}})
        self.env(same)
        root, stderr = self.call(agent_config.lwa_root)
        self.assertEqual(Path(root), Path(same).resolve())
        self.assertNotIn("被忽略", stderr)


class Compatibility(_Base):
    """判据 2: a deployment that only has the old key keeps working."""

    def test_the_old_key_still_answers(self) -> None:
        legacy_wb = self.root / "legacy-wb"
        self.write({"engine": {"lwa_root": str(legacy_wb)}})
        self.env(None)
        root, stderr = self.call(agent_config.lwa_root)
        self.assertEqual(Path(root), legacy_wb.resolve())
        self.assertIn("旧键名", stderr)

    def test_the_old_key_still_reaches_a_caller_that_asks_for_the_root(self) -> None:
        """``root()`` feeds ``doctor``/``inspect``; it must not become env-only."""
        legacy_wb = self.root / "legacy-wb"
        self.write({"engine": {"lwa_root": str(legacy_wb)}})
        self.env(None)
        (root, source), _stderr = self.call(agent_config.root)
        self.assertEqual(Path(root), legacy_wb.resolve())
        self.assertEqual(source, "legacy")

    def test_nothing_declared_is_empty_and_silent(self) -> None:
        """``""`` means "not configured"; only the missing-schema WARN is said."""
        self.write({})
        self.env(None)
        root, stderr = self.call(agent_config.lwa_root)
        self.assertEqual(root, "")
        self.assertIn("schema_version", stderr)
        self.assertNotIn("被忽略", stderr)


class Wording(_Base):
    """判据 3: with neither layer set, the refusal never mentions the old word."""

    def test_the_autostart_refusal_does_not_say_lwa(self) -> None:
        self.write({})
        self.env(None)

        def run():
            with self.assertRaises(autostart.AutostartError) as caught:
                autostart.resolve_root(None)
            return str(caught.exception)

        message, _stderr = self.call(run)
        self.assertNotIn("lwa", message.lower())
        self.assertIn("SAFKC_WORKBENCH", message)

    def test_the_brief_section_says_where_to_declare_it(self) -> None:
        """"not found" without a next step is the failure this replaces."""
        cfg = {"engine": {}}
        self.env(None)
        root, _stderr = self.call(lambda: brief._lwa_root(cfg, None))
        self.assertIsNone(root)
        text = brief._role_items(None, "pm")[0].text
        self.assertNotIn("lwa", text.lower().replace("--lwa", ""))
        self.assertIn("SAFKC_WORKBENCH", text)


class Greps(unittest.TestCase):
    """判据 4: the three commands the issue publishes, run as assertions."""

    def test_no_user_facing_message_names_the_old_key_as_the_way_to_configure(self):
        """① the example/refusal lines: ``grep -n lwa autostart.py`` on those words."""
        source = (PACKAGE / "autostart.py").read_text(encoding="utf-8")
        offenders = [line for line in source.splitlines()
                     if "lwa" in line.lower()
                     and ("示例" in line or "未配置" in line)]
        self.assertEqual(offenders, [])

    def test_only_the_loader_and_config_modules_read_the_key_directly(self):
        """② every direct ``engine.lwa_root`` read sits in the three allowed files."""
        allowed = {"agent_config.py", "config.py", "config_defaults.py"}
        offenders = []
        for path in PACKAGE.glob("*.py"):
            if path.name in allowed:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "engine.lwa_root" in line:
                    offenders.append(f"{path.name}:{number}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_every_consumer_goes_through_the_one_resolver(self):
        """③ the loader's entry points exist, and the projection asks through them."""
        for name in ("lwa_root", "root"):
            self.assertTrue(callable(getattr(agent_config, name)), name)
        # ``agent_config_view`` receives the loader as ``src``; asking the module
        # directly would be a second resolution chain.
        source = (PACKAGE / "agent_config_view.py").read_text(encoding="utf-8")
        self.assertIn("src.lwa_root()", source)


class EveryCallerAgrees(_Base):
    """QA 7276291136 P0: one question, four callers, one answer.

    ``doctor`` used to call ``workbench_root.resolve_root(None)`` — a chain with no
    configuration keys in it — so a deployment the engine was happily using showed
    as "not configured" to the operator reading ``doctor``. The three cases below
    are the three layers a deployment can be declared in, each asked through all
    four entry points, because a divergence is invisible when only one is tested.
    """

    def cross_check(self) -> dict:
        """The four answers, as strings, from the **same** configuration."""
        from super_agent import cli_workbench, workbench_service

        doctor = cli_workbench.workbench_line()[0]
        inspect = workbench_service.inspect(None)
        return {
            "lwa_root": str(agent_config.lwa_root()),
            "root": str(agent_config.root()[0]),
            "doctor": doctor,
            "inspect": str(((inspect.get("evidence") or {}).get("root")) or ""),
        }

    def assert_all_name(self, wb: Path) -> None:
        answers = self.cross_check()
        expected = str(wb.resolve())
        for name, answer in answers.items():
            self.assertIn(expected, answer, f"{name} 的答案里没有 {expected}")
        self.assertNotIn("unresolved", answers["doctor"])

    def test_env_layer(self) -> None:
        self.write({})
        self.env(str(self.root / "env-wb"))
        self.assert_all_name(self.root / "env-wb")

    def test_neutral_key_layer(self) -> None:
        """The key the documentation now names must be *read*, not just accepted."""
        self.write({"engine": {"workbench_root": str(self.root / "env-wb")}})
        self.env(None)
        self.assert_all_name(self.root / "env-wb")
        self.assertEqual(agent_config.root()[1], "named")

    def test_retired_key_layer(self) -> None:
        """The P0 case: this is the shape production is in today."""
        self.write({"engine": {"lwa_root": str(self.root / "legacy-wb")}})
        self.env(None)
        self.assert_all_name(self.root / "legacy-wb")

    def test_the_report_names_the_retired_key(self) -> None:
        """P2-2: printing ``$SAFKC_WORKBENCH`` for a root that came from the key
        is the same error as the P0, one layer down."""
        self.write({"engine": {"lwa_root": str(self.root / "legacy-wb")}})
        self.env(None)
        note, _stderr = self.call(autostart.source_note)
        # The note says "retired key name" and recommends the variable; what it
        # must **not** say is that the variable is where this root came from.
        self.assertIn("旧键名", note)
        self.assertNotEqual(note, "$SAFKC_WORKBENCH")


class RelativeValues(_Base):
    """QA 7276291136 P1-3: a relative value must not follow the working directory.

    ``agent_config`` used to return the text verbatim and let
    ``workbench_root.anchor_for_value`` anchor it at the **checkout**. Resolving it
    inside the declared layer anchored it at the process's cwd instead, so one
    configuration file answered two ways depending on where the command was typed.
    """

    def test_a_relative_value_is_handed_on_verbatim(self) -> None:
        self.write({"engine": {"lwa_root": "new_workbench"}})
        self.env(None)
        root, _stderr = self.call(agent_config.lwa_root)
        self.assertEqual(root, "new_workbench")

    def test_the_answer_does_not_depend_on_the_working_directory(self) -> None:
        import os

        self.write({"engine": {"workbench_root": "new_workbench"}})
        self.env(None)
        before = os.getcwd()
        try:
            os.chdir(self.root)
            here = agent_config.lwa_root()
            os.chdir(self.root.parent)
            there = agent_config.lwa_root()
        finally:
            os.chdir(before)
        self.assertEqual(here, there)
        self.assertEqual(here, "new_workbench")


class WarningOnce(_Base):
    """One command says a migration once, however many callers ask.

    Measured before the fix: ``doctor`` asked the loader for the root twice and the
    reader saw the same sentence twice inside one screen.
    """

    def test_one_answer_one_line(self) -> None:
        from super_agent import workbench_root_declared

        self.write({"engine": {"lwa_root": str(self.root / "legacy-wb")}})
        self.env(None)
        workbench_root_declared._reset_said()
        _root, stderr = self.call(lambda: [agent_config.root(), agent_config.root()])
        self.assertEqual(stderr.count("旧键名"), 1)


class Service(_Base):
    """``inspect``/``doctor`` owe the reader a ``source``, and the page a neutral name."""

    def test_inspect_reports_the_source_it_used(self) -> None:
        from super_agent import workbench_service

        self.write({})
        self.env(str(self.root / "env-wb"))
        out = self.call(lambda: workbench_service.inspect(None))
        self.assertEqual(out[0]["evidence"]["root_source"], "env")

    def test_the_projection_emits_the_neutral_name_not_the_old_one(self) -> None:
        self.write({"engine": {"lwa_root": str(self.root / "legacy-wb")}})
        self.env(None)
        overrides, _stderr = self.call(agent_config.overrides)
        self.assertIn("workbench_root", overrides.get("engine") or {})
        self.assertNotIn("lwa_root", overrides.get("engine") or {})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

#: ``os.chdir`` is process-wide: the lock in conftest.py serialises these.
pytestmark = pytest.mark.chdir
