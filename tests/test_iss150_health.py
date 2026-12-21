"""C1 of ``/health``: the engine block and its restart check (#150).

Criteria here:

2. ``degraded=true`` never reads as green.
3. ``last_loop_at`` older than five minutes is red, ``running`` or not.
4. a config newer than the process is yellow 「改了没重启」.
"""
from __future__ import annotations

import json
import os
import unittest

from health_support import ROOT, Health, section_tag, stamp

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


class TestDeadProcess(Health):
    """A dead pid is red — the one case a fresh heartbeat would otherwise hide.

    QA 7274062593 P0, reproduced before the fix: ``pid: 999999`` with
    ``last_loop_at`` 20 s old gave ``verdict=dead``, ``alive=False`` and
    ``level='ok'``, so the page painted a **green** box around 「未运行」. The
    window is exactly the five minutes after a writer dies, which is the window
    this page exists for.

    Both halves are pinned: ``engine_level`` on the shapes
    ``workbench_ui_view.engine()`` produces (so the rule cannot pass by accident
    of a fixture that omitted a field), and the rendered page (so the class name
    that reaches the browser is the one this test names).
    """

    def test_a_dead_pid_is_red_even_with_a_fresh_heartbeat(self):
        """The QA repro, through the real view: fresh loop, ``running: true``."""
        self.health(pid=999999, running=True, last_loop_at=stamp(20))
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "dead", block["verdict"])
        self.assertFalse(block["alive"])
        self.assertEqual(block["level"], "bad", "死进程不得判成 ok")
        page = self.page()
        self.assertIn(section_tag("engine", "bad"), page)
        self.assertNotIn(section_tag("engine", "ok"), page)

    def test_a_missing_pid_is_red_too(self):
        self.health(pid=None)
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "dead")
        self.assertEqual(block["level"], "bad")
        self.assertNotIn(section_tag("engine", "ok"), self.page())

    def test_the_control_a_live_pid_stays_green(self):
        """The fix must not paint every block red."""
        self.health()
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "healthy")
        self.assertEqual(block["level"], "ok")
        self.assertIn(section_tag("engine", "ok"), self.page())

    def level(self, engine: dict) -> str:
        return workbench_ui_health.engine_level(
            engine, {"restart_pending": False}, {"comparison": "match"})

    def test_verdict_dead_is_enough_without_the_alive_field(self):
        """A caller that hands over only the verdict still gets red."""
        self.assertEqual(self.level({"found": True, "verdict": "dead",
                                     "degraded": False, "last_loop_age_s": 5.0}),
                         "bad")

    def test_alive_false_is_enough_without_the_verdict(self):
        """And the other way round: a field this layer cannot consult is no veto."""
        self.assertEqual(self.level({"found": True, "alive": False, "verdict": "",
                                     "degraded": False, "last_loop_age_s": 5.0}),
                         "bad")

    def test_a_missing_alive_field_is_not_evidence_of_death(self):
        """``None`` on both halves stays ``ok``: absence is not a verdict."""
        self.assertEqual(self.level({"found": True, "degraded": False,
                                     "last_loop_age_s": 5.0}), "ok")


class TestProjectionIsTheJudge(Health):
    """The engine block's health facts come from ``health_projection.project``.

    One judge, not two: ``/healthz`` already answers from that projection, and a
    page that re-probes the pid or re-ages the heartbeat is a second rule that
    can disagree with it (and did: a stopped engine read as 「正常」).
    """

    def test_the_view_calls_the_projection(self):
        from unittest import mock

        from super_agent import health_projection

        self.health()
        with mock.patch.object(workbench_ui_view.health_projection, "project",
                               wraps=health_projection.project) as judged:
            workbench_ui_view.engine(self.root, {}, self.root / "config" / "agent.json", "")
        judged.assert_called_once()
        snapshot, kwargs = judged.call_args.args[0], judged.call_args.kwargs
        self.assertEqual(snapshot.get("pid"), os.getpid())
        self.assertIn("now", kwargs)
        self.assertIn("process_state", kwargs)

    def test_the_view_keeps_no_pid_or_heartbeat_branch_of_its_own(self):
        """No local judge: it never probes a pid, and the verdict follows the
        projection even when the snapshot says the opposite."""
        from unittest import mock

        source = (ROOT / "super_agent" / "workbench_ui_view.py").read_text(encoding="utf-8")
        self.assertNotIn("process_alive(", source, "视图不得自己探 pid")
        # A snapshot that a local rule would call dead — a bogus pid, a cold
        # loop — while the projection says alive. The verdict must follow the
        # projection, which is the only way "one judge" can be observed.
        self.health(pid=999999, last_loop_at=stamp(3600), running=True)
        judged = {"engine_alive": True, "running": True, "ready": True,
                  "degraded": False, "last_error": "", "components": {},
                  "phase": "running", "pid": 999999, "last_seen_at": stamp(1),
                  "process_alive": True, "heartbeat_fresh": True,
                  "last_loop_age_s": 1.0}
        with mock.patch.object(workbench_ui_view.health_projection, "project",
                               return_value=judged):
            block = workbench_ui_view.engine(
                self.root, {}, self.root / "config" / "agent.json", "")
        self.assertEqual(block["verdict"], "healthy", block["verdict"])
        self.assertIs(block["alive"], True)

    def test_the_block_publishes_the_projection_facts(self):
        self.health()
        block = self.view()["engine"]
        self.assertIs(block["alive"], True)
        self.assertIs(block["process_alive"], True)
        self.assertIs(block["heartbeat_fresh"], True)
        self.assertLessEqual(block["last_loop_age_s"], 60.0)

    def test_a_normal_stop_reads_stopped_not_dead(self):
        """A clean stop is not a crash: an old loop and no liveness are expected."""
        self.health(phase="stopped", running=False, last_loop_at=stamp(3600))
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "stopped", block["verdict"])
        self.assertEqual(block["level"], "ok", "正常停止不得判成 crash")
        self.assertNotIn(section_tag("engine", "bad"), self.page())

    def test_a_failed_stop_keeps_its_error_visible(self):
        self.health(phase="stopped", running=False, degraded=True,
                    last_error="source fatal")
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "failed")
        self.assertTrue(block["degraded"])
        self.assertEqual(block["last_error"], "source fatal")
        self.assertEqual(block["level"], "bad")

    def test_a_stalled_engine_is_not_confused_with_a_stop(self):
        self.health(last_loop_at=stamp(600), running=True)
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "stalled")
        self.assertIs(block["heartbeat_fresh"], False)


class TestCommitComparison(unittest.TestCase):
    """QA 7274062593 P2-1: a dirty value must not read as 「与 HEAD 一致」."""

    def test_a_seven_char_prefix_matches(self):
        self.assertTrue(workbench_ui_health._same_commit("6ad7b11", "6ad7b11"))
        self.assertTrue(workbench_ui_health._same_commit("6ad7b11", "6ad7b11abc"))

    def test_a_value_carrying_extra_text_does_not_match(self):
        """The old symmetrical check matched ``"6ad7b11extra"``."""
        self.assertFalse(workbench_ui_health._same_commit("6ad7b11extra", "6ad7b11"))
        self.assertFalse(workbench_ui_health._same_commit("6ad7b11", "6ad7b11extra"))

    def test_a_shorter_than_seven_prefix_does_not_match(self):
        """``git --short`` never emits fewer than seven."""
        self.assertFalse(workbench_ui_health._same_commit("6", "6ad7b11"))
        self.assertFalse(workbench_ui_health._same_commit("6ad7b1", "6ad7b11"))

    def test_a_non_hex_value_is_not_a_commit(self):
        self.assertFalse(workbench_ui_health._same_commit("6ad7b1z", "6ad7b1z"))
        self.assertFalse(workbench_ui_health._same_commit("unknown", "unknown"))

    def test_a_value_longer_than_a_full_sha_is_not_a_commit(self):
        self.assertFalse(workbench_ui_health._same_commit("a" * 41, "a" * 41))

    def test_case_and_whitespace_do_not_change_the_answer(self):
        self.assertTrue(workbench_ui_health._same_commit(" 6AD7B11 ", "6ad7b11"))

    def test_an_empty_side_is_not_a_match(self):
        self.assertFalse(workbench_ui_health._same_commit("", "6ad7b11"))
        self.assertFalse(workbench_ui_health._same_commit("6ad7b11", ""))


