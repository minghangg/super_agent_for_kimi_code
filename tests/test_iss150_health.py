"""C1 of ``/health``: the engine block and its restart check (#150).

Criteria here:

2. ``degraded=true`` never reads as green.
3. ``last_loop_at`` older than five minutes is red, ``running`` or not.
4. a config newer than the process is yellow 「改了没重启」.
"""
from __future__ import annotations

import json

from health_support import Health, section_tag, stamp

from super_agent import (
    workbench_ui_health,
    workbench_ui_view,
)


class TestEngine(Health):
    """C1: the four verdicts, each carried by a word as well as a colour."""

    def test_a_healthy_engine_is_green_and_names_the_commit(self):
        self.health()
        view = self.view()
        block = view["engine"]
        self.assertEqual(block["verdict"], "healthy")
        self.assertEqual(block["level"], "ok")
        page = self.page()
        self.assertIn(section_tag("engine", "ok"), page)
        self.assertIn("与 HEAD 一致", page)

    def test_degraded_is_red_with_the_reason(self):
        """Criterion 2: ``degraded=true`` may never read as green."""
        self.health(degraded=True, last_error="投递被拒：target session is archived")
        block = self.view()["engine"]
        self.assertEqual(block["level"], "bad")
        page = self.page()
        self.assertIn(section_tag("engine", "bad"), page)
        self.assertIn("投递被拒", page)
        self.assertIn("降级", page)
        self.assertNotIn(section_tag("engine", "ok"), page)

    def test_a_stale_loop_is_red_even_though_running_is_true(self):
        """Criterion 3: 10 minutes old is red, and ``running`` does not excuse it.

        The snapshot says ``running: true`` because that is exactly what a crashed
        engine leaves behind — the field is not evidence of life, which is why the
        rule reads ``last_loop_at`` instead.
        """
        self.health(last_loop_at=stamp(600), running=True)
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "stalled")
        self.assertEqual(block["level"], "bad")
        page = self.page()
        self.assertIn(section_tag("engine", "bad"), page)
        self.assertIn("心跳过期", page)

    def test_the_stale_threshold_is_the_one_the_overview_page_uses(self):
        self.assertEqual(workbench_ui_health.HEARTBEAT_STALE_S,
                         workbench_ui_view.HEARTBEAT_STALE_S)

    def test_a_different_commit_is_yellow_not_green(self):
        self.new_config(older_than=3600)
        self.health(code_commit="deadbee")
        block = self.view()["engine"]
        if block["commit"]["comparison"] == "unavailable":
            self.skipTest("这个 checkout 没有 git：比较无法进行，页面已写明原因")
        self.assertEqual(block["commit"]["comparison"], "different")
        self.assertEqual(block["level"], "warn")
        self.assertIn(section_tag("engine", "warn"), self.page())

    def test_no_git_is_unavailable_and_never_raises(self):
        """A checkout without ``git`` still renders; the hint says why.

        Patching the probe rather than the environment: ``git`` exists on both
        CI and this machine, and removing it from ``PATH`` would make the case
        depend on how the test runner was started.
        """
        from unittest import mock

        with mock.patch.object(workbench_ui_health.probes, "current_head",
                               return_value=""):
            workbench_ui_health._HEAD_CACHE.clear()
            check = workbench_ui_health.commit_check("abc1234")
        self.assertEqual(check["comparison"], "unavailable")
        self.assertTrue(check["hint"])


class TestConfig(Health):
    """Criterion 4: a config newer than the process is yellow「改了没重启」."""

    def test_restart_pending_is_yellow(self):
        self.health(started_at=stamp(3600))
        self.new_config()                       # mtime is now, start was an hour ago
        block = self.view()["engine"]
        self.assertTrue(block["config"]["restart_pending"])
        self.assertEqual(block["level"], "warn")
        page = self.page()
        self.assertIn(section_tag("engine", "warn"), page)
        self.assertIn("改了没重启", page)

    def test_a_config_older_than_the_process_is_not_pending(self):
        self.new_config(older_than=7200)
        self.health(started_at=stamp(60))
        block = self.view()["engine"]
        self.assertFalse(block["config"]["restart_pending"])
        self.assertEqual(block["level"], "ok")

    def test_engine_json_counts_too(self):
        """The live deployment's edits land in ``engine.json``; both files count."""
        self.new_config(older_than=7200)
        self.health(started_at=stamp(60))
        engine_json = self.root / "engine.json"
        engine_json.write_text(json.dumps({"role": "supervisor"}), encoding="utf-8")
        block = self.view()["engine"]
        self.assertTrue(block["config"]["restart_pending"])
        self.assertTrue(block["config"]["path"].endswith("engine.json"))

    def test_an_unreadable_mtime_is_warn_not_ok(self):
        """Cannot tell is not "does not need a restart"."""
        block = {"found": True, "degraded": False, "last_loop_age_s": 5.0}
        self.assertEqual(workbench_ui_health.engine_level(
            block, {"restart_pending": None}, {"comparison": "match"}), "warn")


