"""P5 S3: the lease, the adopt-or-start decision, and the stop order.

The fleet's hard properties are all refusals, so most cases here work by
**proving the refusal**:

1. a lease that is expired / mismatched / unmanaged / unknown is never adopted
   and never duplicated;
2. a stale record on a reused pid is not taken over (command-line check);
3. a second controller on one control root is refused by name;
4. ``stop`` revokes first, signals **one pid**, then cleans only that pid's own
   tree - and on POSIX it reports tree cleanup as unsupported instead of
   claiming it;
5. the child is spawned as ``python -m super_agent.launcher run --headless``
   with the S2 config, and a spawn that never writes ``engine.pid`` fails loud.

No real engine is started: ``spawn`` is a recording fake.

Run: ``python -m pytest tests/test_p5_s3_fleet_lifecycle.py -q``
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent import fleet_cli, fleet_controller, fleet_lease, fleet_serve
from super_agent.platform_parts import linux, windows
from super_agent.project_spec import ProjectSpec

KEY = "alpha"
HASH = "0123456789abcdef"


def _spec(key: str = KEY, root: Path | None = None) -> ProjectSpec:
    cwd = (root or Path(".")) / key
    return ProjectSpec(key=key, repo=f"owner/{key}", cwd=cwd, rules_root=None,
                       source_options={"source": "fixture",
                                       "fixture": "D:/fixture.json"},
                       credential_ref=f"{key}-acct")


class _Proc:
    """The spawn result: only ``pid`` and ``wait`` are ever asked for."""

    def __init__(self, pid: int) -> None:
        self.pid = pid


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="p5s3_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / KEY).mkdir(parents=True, exist_ok=True)
        self.control = self.root / "control"
        self.runtime = self.control / "projects" / KEY / "runtime"
        self.runtime.mkdir(parents=True)

    def lease(self, **overrides) -> dict:
        record = {"project_key": KEY, "pid": 4242, "cmdline_hash": HASH,
                  "generation": "g-old", "ttl_s": 90.0, "ts": 1000.0}
        record.update(overrides)
        return fleet_lease.write(self.runtime, record, now=1000.0)

    def engine_pid(self, **overrides) -> None:
        record = {"pid": 4242, "cmdline_hash": HASH,
                  "argv": ["super_agent", "launcher", "run"]}
        record.update(overrides)
        fleet_lease.engine_pid_path(self.runtime).write_text(
            json.dumps(record), encoding="utf-8")

    def state(self, *, alive=True, cmdline_ok=True, now=1000.0) -> dict:
        return fleet_lease.assess(
            self.runtime, project_key=KEY, now=now,
            alive=lambda _pid: alive, cmdline_ok=lambda _pid, _h: cmdline_ok)

    def controller(self, *, alive=True, cmdline_ok=True, now=1000.0,
                   spawn=None, signal=None, wait=None,
                   terminate=None) -> fleet_controller.FleetController:
        # An **advancing** clock: a frozen one makes the stop budget unreachable
        # and the loop spins for ever (measured). Each read moves 10 ms.
        clock = {"t": float(now)}
        spawns = []
        killed = []

        def record_spawn(argv, kwargs):
            spawns.append((argv, kwargs))
            return _Proc(9000 + len(spawns))

        def record_signal(pid):
            killed.append(pid)
            return True, "SIGTERM"

        ctl = fleet_controller.FleetController(
            self.control, {KEY: _spec(KEY, self.root)}, generation="g-new",
            spawn=spawn or record_spawn,
            signal=signal or record_signal,
            # Never reach the real taskkill from a unit test.
            terminate=terminate or (lambda _pid: (False, "test: no force path")),
            wait=wait or (lambda pid: {"alive": True}.get("alive") and
                          (not killed or pid not in killed)),
            alive=lambda _pid: alive, cmdline_ok=lambda _pid, _h: cmdline_ok,
            sleep=lambda _s: None, now=lambda: clock.__setitem__("t", clock["t"] + 0.01)
            or clock["t"], start_timeout_s=0.0)
        ctl.spawns = spawns
        ctl.killed = killed
        return ctl


class TestLeaseExpiryIsExplicit(_Base):
    def test_a_fresh_lease_is_not_expired(self):
        record = self.lease()
        self.assertFalse(fleet_lease.expired(record, now=1030.0))

    def test_past_the_ttl_is_expired(self):
        self.assertTrue(fleet_lease.expired(self.lease(), now=1100.0))

    def test_detached_leases_do_not_expire(self):
        self.assertFalse(fleet_lease.expired(self.lease(detached=True), now=999999.0))

    def test_a_lease_without_a_usable_stamp_is_expired(self):
        self.assertTrue(fleet_lease.expired({"ts": "x"}, now=1000.0))

    def test_write_refuses_a_lease_without_pid_or_generation(self):
        with self.assertRaises(fleet_lease.LeaseError):
            fleet_lease.write(self.runtime, {"generation": "g"})
        with self.assertRaises(fleet_lease.LeaseError):
            fleet_lease.write(self.runtime, {"pid": 1})

    def test_heartbeat_only_extends_its_own_lease(self):
        self.lease()
        renewed = fleet_lease.heartbeat(self.runtime, pid=4242, generation="g-old",
                                        now=1010.0)
        self.assertEqual(renewed["ts"], 1010.0)
        with self.assertRaises(fleet_lease.LeaseError):
            fleet_lease.heartbeat(self.runtime, pid=4242, generation="other")
        with self.assertRaises(fleet_lease.LeaseError):
            fleet_lease.heartbeat(self.runtime, pid=1, generation="g-old")

    def test_a_revoked_lease_cannot_be_renewed(self):
        self.lease()
        fleet_lease.revoke(self.runtime)
        with self.assertRaises(fleet_lease.LeaseError):
            fleet_lease.heartbeat(self.runtime, pid=4242, generation="g-old")


class TestAssessStates(_Base):
    def test_absent_when_nothing_runs(self):
        self.assertEqual(self.state()["state"], "absent")

    def test_adoptable_needs_all_three_checks(self):
        self.lease()
        self.engine_pid()
        self.assertEqual(self.state()["state"], "adoptable")

    def test_a_gone_pid_is_dead(self):
        self.lease()
        self.assertEqual(self.state(alive=False)["state"], "dead")

    def test_a_reused_pid_fails_the_command_line_check(self):
        """Alive + matching pid, but the command line says it is somebody else."""
        self.lease()
        self.engine_pid()
        info = self.state(cmdline_ok=False)
        self.assertEqual(info["state"], "mismatch")
        self.assertIn("命令行", info["reason"])

    def test_an_unknown_probe_is_not_death(self):
        self.lease()
        info = fleet_lease.assess(self.runtime, project_key=KEY, now=1000.0,
                                  alive=lambda _p: None,
                                  cmdline_ok=lambda _p, _h: True)
        self.assertEqual(info["state"], "unknown")

    def test_an_unreadable_command_line_is_unknown_not_mismatch(self):
        """A probe failure must not read as a reused pid (2026-12-14 fleet kill)."""
        self.lease()
        self.engine_pid()
        info = fleet_lease.assess(self.runtime, project_key=KEY, now=1000.0,
                                  alive=lambda _p: True,
                                  cmdline_ok=lambda _p, _h: None)
        self.assertEqual(info["state"], "unknown")
        self.assertIn("读不出", info["reason"])
        self.assertIn("不采用", info["reason"])

    def test_a_live_engine_pid_without_a_lease_is_unmanaged(self):
        self.engine_pid()
        self.assertEqual(self.state()["state"], "unmanaged")

    def test_pids_that_disagree_are_a_mismatch(self):
        self.lease(pid=4242)
        self.engine_pid(pid=4343)
        self.assertEqual(self.state()["state"], "mismatch")

    def test_an_expired_lease_is_named_expired_not_adoptable(self):
        self.lease()
        self.engine_pid()
        self.assertEqual(self.state(now=5000.0)["state"], "expired")

    def test_a_revoked_lease_still_reports_its_running_pid(self):
        self.lease()
        self.engine_pid()
        fleet_lease.revoke(self.runtime)
        info = self.state()
        self.assertEqual(info["state"], "revoked")
        self.assertEqual(info["pid"], 4242)

    def test_a_lease_for_another_project_is_refused(self):
        self.lease(project_key="beta")
        self.engine_pid()
        self.assertEqual(self.state()["state"], "mismatch")


class TestAdoptOrStart(_Base):
    def test_absent_starts_and_writes_the_lease_from_engine_pid(self):
        ctl = self.controller()

        ctl._await_identity = lambda key, root, pid: {
            "project_key": key, "pid": pid, "cmdline_hash": HASH,
            "generation": "g-new", "ttl_s": 90.0}
        report = ctl.start(KEY)
        self.assertEqual(report["action"], "start")
        self.assertEqual(len(ctl.spawns), 1)
        argv = ctl.spawns[0][0]
        # Launcher-level options must precede the subcommand; argparse rejects
        # them after "run" (2026-12-14: every child died at parse time).
        self.assertEqual(argv[1:3], ["-m", "super_agent.launcher"])
        self.assertIn("run", argv)
        self.assertLess(argv.index("--config"), argv.index("run"),
                        "--config 是 launcher 级参数，必须在 run 之前")
        self.assertLess(argv.index("--state-dir"), argv.index("run"))
        self.assertLess(argv.index("--allowlist"), argv.index("run"))
        self.assertIn("--headless", argv)
        self.assertIn("--project", argv)
        self.assertEqual(argv[argv.index("--project") + 1], KEY)
        self.assertTrue(fleet_lease.read(self.runtime), "lease 没有落在 runtime_root")
        self.assertTrue((self.runtime / fleet_controller.CHILD_CONFIG_NAME).is_file())
        self.assertTrue((self.runtime / "allowlist.json").is_file())

    def test_adoptable_is_adopted_not_spawned(self):
        self.lease()
        self.engine_pid()
        ctl = self.controller()
        report = ctl.start(KEY)
        self.assertEqual(report["action"], "adopt")
        self.assertEqual(ctl.spawns, [], "可采用的进程被重复启动")
        self.assertEqual(fleet_lease.read(self.runtime)["generation"], "g-new")

    def test_unmanaged_refuses_instead_of_duplicating(self):
        self.engine_pid()
        ctl = self.controller()
        with self.assertRaises(fleet_controller.FleetError) as caught:
            ctl.start(KEY)
        self.assertEqual(caught.exception.kind, "project")
        self.assertEqual(ctl.spawns, [])

    def test_mismatch_refuses(self):
        self.lease()
        self.engine_pid()
        ctl = self.controller(cmdline_ok=False)
        with self.assertRaises(fleet_controller.FleetError):
            ctl.start(KEY)
        self.assertEqual(ctl.spawns, [])

    def test_expired_is_stopped_before_a_new_start(self):
        self.lease()
        self.engine_pid()
        ctl = self.controller(now=5000.0)
        ctl._await_identity = lambda key, root, pid: {
            "project_key": key, "pid": pid, "cmdline_hash": HASH,
            "generation": "g-new", "ttl_s": 90.0}
        report = ctl.start(KEY)
        self.assertEqual(report["action"], "start")
        self.assertEqual(ctl.killed, [4242], "过期进程没有被先停掉")
        self.assertEqual(len(ctl.spawns), 1, "先起后停会留下双实例")

    def test_decision_shapes_is_pure(self):
        self.lease()
        self.engine_pid()
        decision = self.controller().decide(KEY)
        self.assertEqual((decision.action, decision.state), ("adopt", "adoptable"))
        self.assertEqual(decision.pid, 4242)

    def test_a_child_that_never_writes_engine_pid_fails_loud(self):
        ctl = self.controller()
        with self.assertRaises(fleet_controller.FleetError) as caught:
            ctl.start(KEY)
        self.assertIn("engine.pid", caught.exception.reason)

    def test_a_second_controller_is_refused_by_name(self):
        bogus = self.control / fleet_controller.CONTROLLER_PID_NAME
        bogus.write_text(json.dumps({"pid": os.getpid() + 1, "cmdline_hash": "x"}),
                         encoding="utf-8")
        ctl = self.controller()
        original = fleet_controller.PidLock.is_stale
        fleet_controller.PidLock.is_stale = lambda self, info=None: False
        try:
            with self.assertRaises(fleet_controller.FleetError) as caught:
                ctl.start_all()
        finally:
            fleet_controller.PidLock.is_stale = original
        self.assertEqual(caught.exception.kind, "busy")


class TestStopOrder(_Base):
    def test_stop_revokes_then_signals_one_pid(self):
        self.lease()
        self.engine_pid()
        order = []
        alive = {"yes": True}

        def signal(pid):
            order.append(("signal", pid, fleet_lease.read(self.runtime).get("revoked")))
            alive["yes"] = False          # the graceful signal takes effect
            return True, "SIGTERM"

        ctl = self.controller(signal=signal, wait=lambda _pid: alive["yes"])
        report = ctl.stop(KEY)
        self.assertTrue(report["revoked"])
        self.assertEqual(order[0][0], "signal")
        self.assertTrue(order[0][2], "先发信号后撤租约 ⇒ 顺序错了")
        self.assertEqual(order[0][1], 4242)
        self.assertTrue(report["stopped"])
        self.assertFalse(fleet_lease.read(self.runtime), "停稳后 lease 应清掉")

    def test_an_unmanaged_process_is_not_signalled(self):
        self.engine_pid()
        ctl = self.controller()
        with self.assertRaises(fleet_controller.FleetError):
            ctl.stop(KEY)
        self.assertEqual(ctl.killed, [])

    def test_a_dead_process_clears_the_records(self):
        self.lease()
        ctl = self.controller(alive=False)
        report = ctl.stop(KEY)
        self.assertEqual(report["status"], "already-dead")
        self.assertFalse(fleet_lease.read(self.runtime))

    def test_a_remaining_process_uses_only_its_own_tree(self):
        self.lease()
        self.engine_pid()
        calls = []

        def terminate(pid):
            calls.append(pid)
            return True, "taskkill"

        ctl = self.controller(wait=lambda _pid: True,   # never exits
                              terminate=terminate)
        report = ctl.stop(KEY, wait_s=0.0)
        self.assertEqual(calls, [4242], "树清理必须针对本项目 pid，不能按进程名")
        self.assertEqual(report["tree_cleanup"], "taskkill")

    def test_posix_tree_cleanup_reports_unsupported(self):
        handled, state = linux.procs.terminate_tree(4242)
        self.assertFalse(handled)
        self.assertIn("unsupported", state)

    def test_windows_tree_cleanup_is_taskkill_of_that_pid(self):
        seen = []

        class Done:
            returncode = 0
            stdout = ""
            stderr = ""

        original = windows.procs._run
        windows.procs._run = lambda argv, timeout: seen.append(argv) or Done()
        try:
            handled, state = windows.procs.terminate_tree(4242)
        finally:
            windows.procs._run = original
        self.assertTrue(handled)
        self.assertEqual(state, "taskkill")
        self.assertEqual(seen[0][:2], ["taskkill", "/PID"])
        self.assertIn("4242", seen[0])
        self.assertIn("/T", seen[0])

    def test_a_second_project_is_untouched_by_one_stop(self):
        other = _spec("beta", self.root)
        (self.root / "beta").mkdir()
        ctl = self.controller()
        ctl.specs["beta"] = other
        self.lease()
        self.engine_pid()
        ctl.stop(KEY)
        self.assertNotIn("beta", ctl.killed)


class TestSpecTableAndCli(_Base):
    def write_specs(self) -> Path:
        path = self.root / "specs.json"
        path.write_text(json.dumps({KEY: _spec(KEY, self.root).to_manifest()}),
                        encoding="utf-8")
        return path

    def test_manifest_and_allowlist_entries_both_load(self):
        from super_agent import project_process

        path = self.root / "specs.json"
        path.write_text(json.dumps({
            KEY: _spec(KEY, self.root).to_manifest(),
            "beta": project_process.allowlist_document(
                _spec("beta", self.root))["projects"]["beta"]}), encoding="utf-8")
        specs = fleet_cli.load_specs(path)
        self.assertEqual(sorted(specs), ["alpha", "beta"])
        self.assertEqual(specs[KEY].repo, "owner/alpha")

    def test_unknown_project_is_input_error(self):
        argv = ["--specs", str(self.write_specs()), "--control-root",
                str(self.control), "--project", "gamma", "status"]
        self.assertEqual(fleet_cli.main(argv), fleet_cli.EXIT_INPUT)

    def _patch_probes(self, *, alive=True):
        from super_agent import fleet_lease

        original = (fleet_lease._probe_liveness, fleet_lease._probe_cmdline)
        fleet_lease._probe_liveness = lambda _pid: alive
        fleet_lease._probe_cmdline = lambda _pid, _hash: alive
        self.addCleanup(setattr, fleet_lease, "_probe_liveness", original[0])
        self.addCleanup(setattr, fleet_lease, "_probe_cmdline", original[1])

    def test_status_is_read_only_and_exits_four_when_not_ready(self):
        self.lease()
        self.engine_pid(pid=999)  # the two records disagree
        self._patch_probes()
        argv = ["--specs", str(self.write_specs()), "--control-root",
                str(self.control), "status"]
        before = (self.runtime / fleet_lease.LEASE_NAME).read_text(encoding="utf-8")
        self.assertEqual(fleet_cli.main(argv), fleet_cli.EXIT_PROJECT_REFUSED)
        after = (self.runtime / fleet_lease.LEASE_NAME).read_text(encoding="utf-8")
        self.assertEqual(before, after, "status 改写了 lease")

    def test_status_exits_zero_when_every_project_is_adoptable(self):
        # A real "now" so the fixture lease is not already past its TTL.
        import time as _time

        fleet_lease.write(self.runtime, {"project_key": KEY, "pid": 4242,
                                         "cmdline_hash": HASH,
                                         "generation": "g-old", "ttl_s": 600.0},
                          now=_time.time())
        self.engine_pid()
        self._patch_probes()
        argv = ["--specs", str(self.write_specs()), "--control-root",
                str(self.control), "status"]
        self.assertEqual(fleet_cli.main(argv), fleet_cli.EXIT_OK)

    def test_a_broken_spec_table_is_input_error(self):
        path = self.root / "bad.json"
        path.write_text("[]", encoding="utf-8")
        self.assertEqual(
            fleet_cli.main(["--specs", str(path), "status"]),
            fleet_cli.EXIT_INPUT)


class TestNoBusinessStateCopied(unittest.TestCase):
    """The controller holds no index/outbox/cursor: only the project roots do."""

    def test_the_status_report_carries_paths_not_state(self):
        tmp = tempfile.TemporaryDirectory(prefix="p5s3b_")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        spec = _spec(KEY, root)
        ctl = fleet_controller.FleetController(root / "control", {KEY: spec},
                                               alive=lambda _p: False,
                                               cmdline_ok=lambda _p, _h: True)
        report = fleet_cli.status_report(ctl)
        self.assertNotIn("index", report)
        self.assertEqual(report["projects"][KEY]["state"], "absent")
        self.assertTrue(report["projects"][KEY]["runtime_root"].endswith("runtime"))


class TestTheDeploymentBaseReachesTheChild(_Base):
    """``--base`` is how the deployment's private sections reach a child.

    Without it the child config is built on the public defaults and loses the
    deployment layer (charter supplement root, model profiles, workbench root) -
    the 2026-12-14 fleet bring-up measured both children starting without one.
    The spec still wins on every project-specific key.
    """

    def test_prepare_carries_the_base_and_keeps_the_spec_overrides(self):
        from super_agent import config as config_mod

        base = config_mod.load(None, {
            "engine": {"supervisor_sid": "session-supervisor",
                       "session_events_path": ""},
            "github": {"source": "live", "repo": "evil/other",
                       "poll_interval_s": 30}})
        ctl = self.controller()
        ctl._base = base
        ctl.prepare(KEY)
        cfg = json.loads((self.runtime / "engine.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["engine"]["supervisor_sid"], "session-supervisor")
        self.assertEqual(cfg["github"]["poll_interval_s"], 30)
        # The spec's own source options win over the base's github section.
        self.assertEqual(cfg["github"]["source"], "fixture")
        self.assertEqual(cfg["github"]["repo"], f"owner/{KEY}")

    def test_without_a_base_the_child_runs_on_the_public_defaults(self):
        ctl = self.controller()
        ctl.prepare(KEY)
        cfg = json.loads((self.runtime / "engine.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["engine"]["supervisor_sid"], "")

    def test_fleet_cli_main_passes_the_base_file_through(self):
        specs = self.root / "specs.json"
        specs.write_text(json.dumps(
            {KEY: {"repo": f"owner/{KEY}", "cwd": str(self.root / KEY),
                   "mode": "assist"}}), encoding="utf-8")
        base = self.root / "base.json"
        base.write_text(json.dumps(
            {"github": {"poll_interval_s": 45}}), encoding="utf-8")
        ctl = fleet_cli._controller(argparse.Namespace(
            specs=str(specs), control_root=str(self.control), project=None,
            base=str(base)))
        self.assertEqual(ctl._base["github"]["poll_interval_s"], 45)


class TestServeTickRenewsTheUnverifiable(unittest.TestCase):
    """``unknown`` keeps its lease: a transient probe failure must not cascade.

    2026-12-14 measured the failure mode this prevents: one unreadable
    command-line probe made assess report ``mismatch``, renewal stopped, and
    both healthy children were killed by their lease guards one TTL later.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        fleet_lease.write(self.runtime,
                          {"project_key": "alpha", "pid": 4242,
                           "cmdline_hash": "h", "generation": "g1",
                           "ttl_s": 90.0},
                          now=1000.0)

    def _controller(self, state: str):
        runtime = self.runtime

        class _Ctl:
            specs = {"alpha": object()}

            def __init__(self, state):
                self._state = state

            def assess(self, key):
                return {"state": self._state, "pid": 4242,
                        "lease": {"pid": 4242, "generation": "g1"}}

            def runtime_root(self, key):
                return runtime

        return _Ctl(state)

    def test_adoptable_is_renewed(self):
        report = fleet_serve.tick(self._controller("adoptable"))
        self.assertEqual(report["alpha"], "renewed")

    def test_unknown_is_renewed_too_and_says_so(self):
        report = fleet_serve.tick(self._controller("unknown"))
        self.assertEqual(report["alpha"], "renewed (probe unknown)")

    def test_mismatch_is_not_renewed(self):
        report = fleet_serve.tick(self._controller("mismatch"))
        self.assertEqual(report["alpha"], "mismatch")


if __name__ == "__main__":
    unittest.main()
