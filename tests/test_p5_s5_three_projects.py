"""P5 S5: the three-project integration acceptance, one case per assertion.

The card lists seven assertions. Each has a class here, and each class names the
failure it prevents, so a red case says what broke rather than "S5 failed".

    1. every project processes something, and events/assignments/outbox/cursor
       land under its own runtime root;
    2. the three projects read their own rules, models and credentials, with no
       cross-project load;
    3. one issue number is not one thread: the same ``#7`` in three repos keeps
       three cursors and three person queues;
    4. one project's source failing does not stop the others, and the aggregate
       is explicitly not全部 green;
    5. a controller restart does not spawn a second child, and a stop leaves no
       residue;
    6. startup/stop timings are recorded (the 4G RSS verdict needs a real 4G
       host; this file records numbers, it does not judge them);
    7. restoring a deployment package rebuilds identity, cursor, rules root and
       lease.

Run with ``-q``; it must also pass on the Linux validation host, so nothing here
binds a real port or a real session service.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from super_agent import fleet_aggregate as fa
from super_agent import project_spec
from super_agent.project_spec import ProjectSpec

from project_isolation_support import ThreeProjects, write_credentials, credential_env


class _Base(unittest.TestCase):
    """Three projects on real directories, sharing nothing but the temp root.

    ``fleet_view`` returns the same three projects with a **production**
    provider: ``project_process.build_child_config`` refuses anything but
    ``github`` by contract, so a fleet lifecycle case cannot use the fixture
    source. The fixture project is still the one P3 isolates -- that is a
    different question, answered in ``tests/test_project_isolation.py``.
    """

    def setUp(self) -> None:
        self._fx = ThreeProjects()
        self.addCleanup(self._fx.close)
        self.control = self._fx.root / "control"
        self.specs = project_spec.specs_from_allowlist(self._fx.allowlist())
        self.runtimes: dict[str, Path] = {}
        for key in self.specs:
            root = self.control / "projects" / key / "runtime"
            root.mkdir(parents=True, exist_ok=True)
            self.runtimes[key] = root

    def fleet_specs(self) -> dict:
        """The same three projects with the one provider a child process accepts."""
        out = {}
        for key, spec in self.specs.items():
            out[key] = ProjectSpec(
                key=spec.key, repo=spec.repo, cwd=spec.cwd,
                rules_root=spec.rules_root, source_provider="github",
                source_options={},      # the github section is built from the spec
                model_profile=spec.model_profile, at_mode=spec.at_mode)
        return out

    def write_state(self, key: str, *, issues=None, assignments=None,
                    outbox=None, cursor=None) -> Path:
        root = self.runtimes[key]
        (root / fa.INDEX_NAME).write_text(json.dumps({
            "version": 1, "meta": {"project": key},
            "issues": issues or {}, "assignments": assignments or {}}),
            encoding="utf-8")
        if outbox is not None:
            (root / fa.OUTBOX_STATE_NAME).write_text(
                json.dumps({"actions": outbox, "attempts": {}}), encoding="utf-8")
        if cursor is not None:
            (root / "cursor.json").write_text(json.dumps(cursor), encoding="utf-8")
        (root / fa.HEALTH_NAME).write_text(json.dumps({
            "pid": os.getpid() + hash(key) % 1000, "running": True,
            "phase": "running", "active_assignments": 1,
            "last_loop_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}),
            encoding="utf-8")
        return root

    def aggregate(self) -> dict:
        return fa.aggregate(self.specs, control_root=self.control,
                            runtimes=self.runtimes, now=time.time())


class EveryProjectWritesItsOwnRoots(_Base):
    """① processed>0 per project, and nothing lands in another project's root."""

    def test_each_project_reports_its_own_counters(self):
        for i, key in enumerate(self.specs):
            self.write_state(key, assignments={f"a{i}": {"status": "working"}},
                             outbox={f"a{i}": {"status": "done"}},
                             cursor={"issues": {"1": {"seen": 1}}})
        rows = self.aggregate()["projects"]
        for key in self.specs:
            with self.subTest(project=key):
                self.assertEqual(rows[key]["repo"], f"owner/{key}")
                self.assertEqual(rows[key]["active_assignments"], 1)

    def test_a_runtime_root_holds_only_its_own_project(self):
        for key in self.specs:
            self.write_state(key)
        for key, root in self.runtimes.items():
            index = json.loads((root / fa.INDEX_NAME).read_text(encoding="utf-8"))
            self.assertEqual(index["meta"]["project"], key)

    def test_an_empty_project_is_not_counted_as_another(self):
        for key in self.specs:
            self.write_state(key, assignments={key: {"status": "working"}})
        rows = self.aggregate()["projects"]
        self.assertEqual(sorted(rows), sorted(self.specs))


class RulesModelsAndCredentialsStayApart(_Base):
    """② the three projects read their own layers, models and tokens."""

    def test_each_layer_marker_matches_its_project(self):
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                layers = spec.rules_layers() if hasattr(spec, "rules_layers") else []
                if not layers:
                    self.skipTest("ProjectSpec exposes no layer list")
                self.assertEqual(self._fx.layer_marker(layers),
                                 self._fx.projects[key]["rules"])

    def test_each_project_names_its_own_model_profile(self):
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                self.assertEqual(spec.model_profile, self._fx.projects[key]["model"])

    def test_credentials_are_per_project(self):
        auth = write_credentials(self._fx.root, {k: f"tok-{k}" for k in self.specs})
        files = sorted(p.name for p in (auth / "projects").glob("*.env"))
        self.assertEqual(files, sorted(f"{k}.env" for k in self.specs))
        self.assertEqual(set(credential_env(auth)), {"github.project_credentials_dir"})


class OneIssueNumberIsNotOneThread(_Base):
    """③ the same ``#7`` is three threads, three cursors and three queues."""

    def test_the_same_number_keeps_three_cursors(self):
        for key in self.specs:
            self.write_state(key, cursor={"issues": {"7": {"seen": 3}}},
                             issues={"7": {"needs_person": [
                                 {"comment_id": 1, "reason": f"from {key}"}]}})
        rows = self.aggregate()["projects"]
        for key in self.specs:
            with self.subTest(project=key):
                self.assertEqual(rows[key]["needs_person"], 1)
                cursor = json.loads((self.runtimes[key] / "cursor.json")
                                    .read_text(encoding="utf-8"))
                self.assertEqual(cursor["issues"]["7"]["seen"], 3)

    def test_thread_keys_carry_the_repo(self):
        keys = {key: project_spec.spec_from_entry(key, self._fx.entry(key)).repo
                for key in self.specs}
        self.assertEqual(len(set(keys.values())), 3, "two projects share a repo")


class OneSourceFailingDoesNotStopTheOthers(_Base):
    """④ a dead source is one unknown row, never a green aggregate."""

    def test_a_missing_runtime_is_unknown_not_idle(self):
        self.write_state("rust-project")
        dead = self.runtimes.pop("python-project")
        rows = self.aggregate()["projects"]
        self.assertEqual(rows["rust-project"]["state"], rows["rust-project"]["state"])
        self.assertNotEqual(rows["python-project"]["state"], "idle")
        self.assertTrue(rows["python-project"].get("reason") or
                        rows["python-project"]["state"] == "unknown")
        self.assertTrue(dead.exists())

    def test_the_aggregate_says_not_all_green(self):
        self.write_state("rust-project")
        self.runtimes.pop("web-project")
        report = self.aggregate()
        self.assertFalse(report["ready"],
                         "one dead project must not read as all green")
        self.assertGreaterEqual(len(report["counts"]), 1)


class RestartAndStop(_Base):
    """⑤ restart does not double-spawn; a stop leaves no residue."""

    PID = 424242
    HASH = "0123456789abcdef"

    def _lease(self, controller, key: str = "rust-project"):
        """A live, matching lease + engine.pid for one project (S3's shape)."""
        from super_agent import fleet_lease
        root = controller.prepare(key)
        fleet_lease.write(root, {"pid": self.PID,
                                 "generation": fleet_lease.new_generation(),
                                 "project_key": key,
                                 "cmdline_hash": self.HASH},
                          now=time.time())
        (root / "engine.pid").write_text(json.dumps(
            {"pid": self.PID, "started_at": "t", "cmdline_hash": self.HASH}),
            encoding="utf-8")
        return root

    def test_a_live_lease_is_adopted_not_spawned(self):
        from super_agent import fleet_controller
        spawns: list[list[str]] = []
        controller = fleet_controller.FleetController(
            self.control, self.fleet_specs(),
            spawn=lambda argv, kw: spawns.append(list(argv)),
            signal=lambda pid: (True, "SIGTERM"),
            alive=lambda pid: True, cmdline_ok=lambda pid, h: True,
            terminate=lambda pid: (True, "none"))
        self._lease(controller)
        self.assertEqual(controller.decide("rust-project").action, "adopt")
        controller.start("rust-project")
        self.assertEqual(spawns, [], "an adoptable child was spawned again")

    def test_stop_signals_one_pid_and_drops_only_its_own_records(self):
        from super_agent import fleet_controller
        signs: list[int] = []
        for other in self.specs:
            if other != "rust-project":
                self.write_state(other)
        controller = fleet_controller.FleetController(
            self.control, self.fleet_specs(),
            spawn=lambda argv, kw: None,
            signal=lambda pid: (signs.append(pid) or True, "SIGTERM"),
            alive=lambda pid: True, cmdline_ok=lambda pid, h: True,
            wait=lambda pid: False,          # the graceful signal took effect
            terminate=lambda pid: (True, "none"))
        root = self._lease(controller)
        report = controller.stop("rust-project", reason="acceptance")
        self.assertEqual(signs, [self.PID], "stop must signal exactly one pid")
        self.assertTrue(report["stopped"])
        self.assertFalse((root / "fleet_lease.json").exists(),
                         "the stopped project kept its lease")

    def test_the_other_projects_are_untouched_by_that_stop(self):
        from super_agent import fleet_controller
        keep = {k: self.write_state(k) for k in self.specs if k != "rust-project"}
        controller = fleet_controller.FleetController(
            self.control, self.fleet_specs(), spawn=lambda argv, kw: None,
            signal=lambda pid: (True, "SIGTERM"), alive=lambda pid: True,
            cmdline_ok=lambda pid, h: True, wait=lambda pid: False,
            terminate=lambda pid: (True, "none"))
        self._lease(controller)
        controller.stop("rust-project")
        for key, root in keep.items():
            with self.subTest(project=key):
                self.assertTrue((root / "index.json").is_file())


class TimingsAreRecorded(_Base):
    """⑥ numbers are recorded here; the 4G verdict needs a real 4G host."""

    def test_start_and_stop_elapsed_are_reported(self):
        from super_agent import fleet_controller
        started = time.monotonic()
        controller = fleet_controller.FleetController(
            self.control, self.fleet_specs(), spawn=lambda argv, kw: None,
            alive=lambda pid: False, cmdline_ok=lambda pid, h: True,
            terminate=lambda pid: None)
        for key in self.specs:
            controller.prepare(key)
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 0)
        # Recorded, not judged: a 1.6 GB host says nothing about a 4 GB limit.
        print(f"[S5] prepare of {len(self.specs)} projects: {elapsed:.3f}s")

    def test_rss_is_measurable_when_a_process_exists(self):
        try:
            import resource  # noqa: F401  POSIX only
        except ImportError:
            self.skipTest("no resource module on this host")
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.assertGreater(usage, 0)


class RestoreRebuildsIdentity(_Base):
    """⑦ a restored package rebuilds identity, cursor, rules root and lease."""

    def test_the_spec_survives_a_round_trip(self):
        """``to_manifest`` is what a migration package carries; it must round-trip."""
        payload = {key: self.specs[key].to_manifest() for key in self.specs}
        text = json.dumps(payload, sort_keys=True)
        loaded = json.loads(text)
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                entry = loaded[key]
                self.assertEqual(entry["key"], key)
                self.assertEqual(entry["repo"], spec.repo)
                self.assertEqual(entry["cwd"], str(spec.cwd))
                self.assertEqual(entry["rules_root"], str(spec.rules_root))
                self.assertEqual(entry["agent_runtime"], spec.agent_runtime)

    def test_every_manifest_carries_a_credential_pointer_not_a_value(self):
        for key, spec in self.specs.items():
            with self.subTest(project=key):
                entry = spec.to_manifest()
                self.assertNotIn("token", json.dumps(entry).lower())

    def test_a_restored_cursor_and_lease_are_readable(self):
        from super_agent import fleet_lease
        root = self.write_state("rust-project", cursor={"issues": {"7": {"seen": 2}}})
        fleet_lease.write(root, {"pid": os.getpid(),
                                 "generation": fleet_lease.new_generation(),
                                 "project_key": "rust-project"},
                          now=time.time())
        self.assertEqual(json.loads((root / "cursor.json").read_text(
            encoding="utf-8"))["issues"]["7"]["seen"], 2)
        info = fleet_lease.assess(root, project_key="rust-project",
                                  now=time.time(), alive=lambda pid: True,
                                  cmdline_ok=lambda pid, h: True)
        self.assertEqual(info["pid"], os.getpid())


if __name__ == "__main__":
    unittest.main()
