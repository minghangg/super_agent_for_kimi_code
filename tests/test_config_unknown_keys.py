"""Unknown config keys are refused by name (P1-2 B).

Why this file exists
--------------------
``config.validate`` checked the shape of keys it knew and said nothing about the
ones it did not, so ``workbench_ui.prot`` merged, validated by nobody, and was
then read by nothing: the page bound its default port and the deployment
believed it had chosen one. A rule that only names *seen* typos answers that
until the next typo.

Three properties, one case each:

* **the registry is the rule** -- a key absent from
  ``config_defaults.ALLOWED_KEYS`` is refused wherever it appears, so a new
  typo needs no new check;
* **the message is usable** -- full path, plus the nearest declared key when
  there is one (``workbench_ui.prot`` → ``port``);
* **the plugin namespace is the only free-form one** --
  ``sources.<provider>.options`` accepts any key; the same key one level up is
  refused, so "accepted here" cannot drift into "accepted anywhere".

Run: ``python -m pytest tests/test_config_unknown_keys.py -q``
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from super_agent import config, config_defaults

ROOT = Path(__file__).resolve().parents[1]


def _load(overrides: dict) -> dict:
    return config.load(None, overrides)


class UnknownKeyIsRefused(unittest.TestCase):
    """The task card's case, and its neighbours in each declared section."""

    def test_workbench_ui_prot_is_refused_and_names_port(self):
        with self.assertRaises(config.ConfigError) as caught:
            _load({"workbench_ui": {"prot": 58733}})
        message = str(caught.exception)
        self.assertIn("workbench_ui.prot", message)
        self.assertIn("port", message)

    def test_a_typo_in_each_declared_section_is_refused(self):
        for overrides, path in (
                ({"engine": {"cooldown_ss": 1}}, "engine.cooldown_ss"),
                ({"github": {"souce": "none"}}, "github.souce"),
                ({"bus": {"prot": 1}}, "bus.prot"),
                ({"store": {"max_event_line": 10}}, "store.max_event_line"),
                ({"paths": {"state_dr": "x"}}, "paths.state_dr"),
                ({"readapi": {"prot": 1}}, "readapi.prot"),
                ({"mod": "observe"}, "mod")):
            with self.subTest(path=path):
                with self.assertRaises(config.ConfigError) as caught:
                    _load(overrides)
                self.assertIn(path, str(caught.exception))

    def test_a_nested_section_is_checked_one_level_deeper(self):
        with self.assertRaises(config.ConfigError) as caught:
            _load({"github": {"prot": 1}})
        self.assertIn("github.prot", str(caught.exception))

    def test_a_comment_key_is_documentation_not_configuration(self):
        """The sample files carry ``_comment`` beside the keys they explain."""
        cfg = _load({"_comment": "x", "engine": {"_note": "y"}})
        self.assertEqual(cfg["engine"]["cooldown_s"], config.DEFAULTS["engine"]["cooldown_s"])


class ThePluginNamespaceIsTheOnlyFreeFormOne(unittest.TestCase):
    """``sources.<provider>.options`` is reserved for future source plugins."""

    def test_any_key_under_options_is_accepted(self):
        cfg = _load({"sources": {"myplug": {"options": {"whatever": [1, 2]}}}})
        self.assertEqual(cfg["sources"]["myplug"]["options"]["whatever"], [1, 2])

    def test_a_key_beside_options_is_refused(self):
        with self.assertRaises(config.ConfigError) as caught:
            _load({"sources": {"myplug": {"frobnicate": 1}}})
        message = str(caught.exception)
        self.assertIn("sources.myplug.frobnicate", message)
        self.assertIn("options", message)

    def test_options_must_be_an_object(self):
        with self.assertRaises(config.ConfigError):
            _load({"sources": {"myplug": {"options": 5}}})


class LegalConfigurationsStillLoad(unittest.TestCase):
    """The rule refuses typos, not history: what works today keeps working."""

    def test_the_init_floor_loads(self):
        """``cli init`` writes exactly this; refusing it would break a new root."""
        floor = {"role": "supervisor", "mode": "observe", "state_dir": "data",
                 "legacy_state_dir": "",
                 "github": {"source": "none",
                            "on_hold_labels": ["stage:on-hold"]},
                 "engine": {"creation_mode": "pm_created"}}
        self.assertEqual(config.validate(config._deep_merge(config.DEFAULTS, floor))["mode"],
                         "observe")

    def test_the_shipped_sample_loads(self):
        """RULES §12 keeps the sample beside DEFAULTS; both must stay legal."""
        sample = json.loads((ROOT / "config" / "sample.engine.json").read_text(encoding="utf-8"))
        config.validate(config._deep_merge(config.DEFAULTS, sample))

    def test_every_defaulted_key_is_declared(self):
        """A key in DEFAULTS but not in the registry would be refused on load."""
        declared = config_defaults.ALLOWED_KEYS
        for key, value in config_defaults.DEFAULTS.items():
            self.assertIn(key, declared[""], f"DEFAULTS.{key} 未登记")
            allowed = declared.get(key)
            if isinstance(value, dict) and allowed is not None:
                for sub in value:
                    self.assertIn(sub, allowed, f"DEFAULTS.{key}.{sub} 未登记")


if __name__ == "__main__":
    unittest.main()
