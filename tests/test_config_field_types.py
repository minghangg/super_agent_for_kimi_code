"""Numeric and boolean fields are validated, not coerced (P1-2 A).

Why this file exists
--------------------
``github.client.configure`` used to normalise instead of validate: ``"false"``
became True (``bool`` of a non-empty string), ``-1`` became 0, ``0`` became 1,
and ``int("abc")`` fell back to the shipped default. Every one of those turned a
configuration mistake into a policy nobody chose, and the run reported healthy.
``bus.port`` had no check at all, so ``int("abc")`` surfaced mid-round as a
``ValueError`` traceback instead of naming the key.

Three properties, and each case answers one:

* **the task card's three values are refused**: ``max_concurrent='abc'``,
  ``local_cache_ttl_s=-1``, and a bool in each of the three slots;
* **the message names the key**: ``github.max_concurrent``, not ``bad value``;
* **a legal old config is untouched**: the shipped defaults and every value a
  working deployment can already hold still load, and the normalised result
  equals what the client used before.

Run: ``python -m pytest tests/test_config_field_types.py -q``
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import config, config_validation
from super_agent.github import client as gh_client


class GithubPolicyIsValidated(unittest.TestCase):
    """The three fields ``github.client`` reads."""

    def setUp(self):
        self.addCleanup(gh_client.configure, config.DEFAULTS["github"])
        gh_client.configure(config.DEFAULTS["github"])

    def test_the_task_cards_three_values_are_refused(self):
        cases = {
            "max_concurrent='abc'": ({"max_concurrent": "abc"},
                                     "github.max_concurrent"),
            "local_cache_ttl_s=-1": ({"local_cache_ttl_s": -1},
                                     "github.local_cache_ttl_s"),
            "etag_cache='false'": ({"etag_cache": "false"}, "github.etag_cache"),
        }
        for label, (section, named) in cases.items():
            with self.subTest(label), self.assertRaises(config.ConfigError) as caught:
                config_validation.github_policy(section)
            self.assertIn(named, str(caught.exception))

    def test_a_bool_in_a_numeric_slot_is_refused(self):
        """``True`` is an ``int`` in Python; it is not a count or a TTL."""
        for section, named in (({"max_concurrent": True}, "max_concurrent"),
                               ({"local_cache_ttl_s": False}, "local_cache_ttl_s")):
            with self.subTest(section=section), \
                    self.assertRaises(config.ConfigError) as caught:
                config_validation.github_policy(section)
            self.assertIn(named, str(caught.exception))

    def test_a_non_bool_in_the_boolean_slot_is_refused(self):
        for value in ("false", 0, 1, None, [], {}):
            with self.subTest(value=value), \
                    self.assertRaises(config.ConfigError):
                config_validation.github_policy({"etag_cache": value})

    def test_the_ranges_are_enforced(self):
        cases = (
            ({"max_concurrent": 0}, "github.max_concurrent must be >= 1"),
            ({"max_concurrent": -3}, "github.max_concurrent must be >= 1"),
            ({"max_concurrent": config_validation.MAX_CONCURRENT_CAP + 1},
             "github.max_concurrent must be <="),
            ({"local_cache_ttl_s": -0.5}, "github.local_cache_ttl_s must be >= 0"),
            ({"local_cache_ttl_s": config_validation.MAX_CACHE_TTL_S + 1},
             "github.local_cache_ttl_s must be <="),
        )
        for section, expected in cases:
            with self.subTest(section=section), \
                    self.assertRaises(config.ConfigError) as caught:
                config_validation.github_policy(section)
            self.assertIn(expected, str(caught.exception))

    def test_the_normalised_answer_keeps_its_old_shape(self):
        """The types the client used before: bool, float, int."""
        out = config_validation.github_policy({})
        self.assertIs(out["etag_cache"], True)
        self.assertEqual(out["local_cache_ttl_s"], 300.0)
        self.assertIsInstance(out["local_cache_ttl_s"], float)
        self.assertEqual(out["max_concurrent"], 3)
        self.assertIsInstance(out["max_concurrent"], int)

    def test_zero_ttl_is_legal(self):
        """0 means "revalidate every time", which is a real choice."""
        self.assertEqual(config_validation.github_policy({"local_cache_ttl_s": 0})
                         ["local_cache_ttl_s"], 0.0)

    def test_the_client_refuses_and_keeps_the_previous_policy(self):
        before = gh_client.policy()
        with self.assertRaises(config.ConfigError):
            gh_client.configure({"max_concurrent": "abc"})
        self.assertEqual(gh_client.policy(), before)

    def test_the_client_uses_the_one_rule(self):
        """No second copy of the bounds: the client's answer equals the gate's."""
        section = {"etag_cache": False, "local_cache_ttl_s": 42,
                   "max_concurrent": 2}
        self.assertEqual(gh_client.configure(section),
                         config_validation.github_policy(section))


class TheLoadGateRefusesToo(unittest.TestCase):
    """``config.load`` is the startup gate: a bad file must not reach a run."""

    def _load(self, github: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.json"
            path.write_text(json.dumps({"github": github}), encoding="utf-8")
            return config.load(path)

    def test_a_bad_policy_in_a_file_is_refused_at_load(self):
        for section in ({"max_concurrent": "abc"},
                        {"local_cache_ttl_s": -1},
                        {"etag_cache": "false"}):
            with self.subTest(section=section), \
                    self.assertRaises(config.ConfigError):
                self._load(section)

    def test_a_legal_file_loads_and_keeps_its_values(self):
        cfg = self._load({"max_concurrent": 8, "local_cache_ttl_s": 0,
                          "etag_cache": False})
        self.assertEqual(cfg["github"]["max_concurrent"], 8)
        self.assertEqual(cfg["github"]["local_cache_ttl_s"], 0)
        self.assertIs(cfg["github"]["etag_cache"], False)


class OtherNumbersAndBooleans(unittest.TestCase):
    """The fields that had no check at all, or were coerced by their consumer."""

    def test_bus_port_is_an_integer_in_range(self):
        for bad in ("58800", 0, 70000, True, 1.5):
            with self.subTest(bad=bad), \
                    self.assertRaises(config.ConfigError) as caught:
                config.validate({**config.load(), "bus": {"port": bad}})
            self.assertIn("bus.port", str(caught.exception))

    def test_poll_interval_must_be_a_positive_number(self):
        for bad in (0, -1, "60", True):
            with self.subTest(bad=bad), \
                    self.assertRaises(config.ConfigError) as caught:
                cfg = config.load()
                cfg["github"]["poll_interval_s"] = bad
                config.validate(cfg)
            self.assertIn("github.poll_interval_s", str(caught.exception))

    def test_counts_are_integers_not_strings_or_bools(self):
        for key in ("max_issues", "max_comments_per_issue"):
            for bad in ("100", True, 0):
                with self.subTest(key=key, bad=bad), \
                        self.assertRaises(config.ConfigError) as caught:
                    cfg = config.load()
                    cfg["github"][key] = bad
                    config.validate(cfg)
                self.assertIn(f"github.{key}", str(caught.exception))

    def test_delivery_recovery_every_accepts_zero(self):
        """0 and 1 both mean "every round"; the range starts at 0."""
        cfg = config.load()
        cfg["github"]["delivery_recovery_every"] = 0
        self.assertEqual(config.validate(cfg)["github"]["delivery_recovery_every"], 0)
        cfg["github"]["delivery_recovery_every"] = -1
        with self.assertRaises(config.ConfigError):
            config.validate(cfg)

    def test_a_boolean_field_still_refuses_a_string(self):
        cfg = config.load()
        cfg["engine"]["archived_crosscheck"] = "true"
        with self.assertRaises(config.ConfigError):
            config.validate(cfg)

    def test_engine_ports_are_integers_in_range(self):
        cfg = config.load()
        cfg["engine"]["at_question_port"] = 0
        with self.assertRaises(config.ConfigError) as caught:
            config.validate(cfg)
        self.assertIn("engine.at_question_port", str(caught.exception))


class AWorkingConfigIsUntouched(unittest.TestCase):
    """The acceptance line: legal old configs keep loading, unchanged."""

    def test_the_shipped_defaults_load(self):
        cfg = config.load()
        self.assertEqual(cfg["github"]["max_concurrent"], 3)
        self.assertEqual(cfg["github"]["local_cache_ttl_s"], 300)
        self.assertIs(cfg["github"]["etag_cache"], True)

    def test_a_deployment_shaped_file_loads_unchanged(self):
        doc = {
            "mode": "assist",
            "github": {"source": "live", "repo": "owner/name",
                       "poll_interval_s": 3600, "max_issues": 20,
                       "max_comments_per_issue": 50, "max_concurrent": 4,
                       "local_cache_ttl_s": 60, "etag_cache": False},
            "bus": {"port": 58800, "timeout_s": 2.0},
            "store": {"max_event_lines": 10000, "max_outbox_lines": 5000,
                      "outbox_stale_s": 300},
            "engine": {"cooldown_s": 900, "at_question_port": 58731,
                       "max_closed_thread_checks": 10, "release_timeout_s": 1800},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            cfg = config.load(path)
        for section, values in doc.items():
            if isinstance(values, dict):
                for key, value in values.items():
                    self.assertEqual(cfg[section][key], value, f"{section}.{key}")

    def test_no_environment_leak_is_needed(self):
        """The gate reads the document, not the shell."""
        self.assertEqual(os.environ.get("SAFKC_GITHUB_MAX_CONCURRENT"), None)


if __name__ == "__main__":
    unittest.main()
