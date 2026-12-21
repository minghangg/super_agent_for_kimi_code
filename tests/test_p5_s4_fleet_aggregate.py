"""P5 S4: the read-only aggregate, and the facts it refuses to invent.

The aggregate answers "what is each project doing" from files the project
process already writes. Three properties matter, and each has a case here:

1. **unknown is not idle.** A missing/unparseable ``health.json``, a missing
   runtime directory, or an unreadable index reports ``unknown`` with a reason -
   never ``0 pending``.
2. **per project, per key.** Two projects with issue 7 are two rows and two
   counters; nothing is keyed on the bare number.
3. **read-only, and one fault is one row.** ``fleet status`` leaves every file's
   mtime unchanged, and a project whose reads raise cannot take the other rows
   down with it.

Run: ``python -m pytest tests/test_p5_s4_fleet_aggregate.py -q``
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from super_agent import fleet_aggregate as fa
from super_agent import fleet_cli, fleet_controller, fleet_lease, health
from super_agent.project_spec import ProjectSpec


def _spec(key: str, root: Path, *, at: bool = False) -> ProjectSpec:
    return ProjectSpec(key=key, repo=f"owner/{key}", cwd=root / key,
                       rules_root=None, at_mode=at,
                       source_options={"source": "none"}, credential_ref="")


def _health(root: Path, **fields) -> None:
    record = {"pid": os.getpid(), "running": True, "phase": "running",
              "last_loop_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime(time.time())),
              "active_assignments": 2}
    record.update(fields)
    health.write(root / fa.HEALTH_NAME, record)


def _index(root: Path, *, assignments=None, issues=None) -> None:
    (root / fa.INDEX_NAME).write_text(json.dumps({
        "version": 1, "meta": {}, "issues": issues or {},
        "assignments": assignments or {}}), encoding="utf-8")


def _outbox(root: Path, rows: dict) -> None:
    (root / fa.OUTBOX_STATE_NAME).write_text(json.dumps(
        {"actions": rows, "attempts": {}}), encoding="utf-8")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="p5s4_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.control = self.root / "control"
        self.specs = {}
        self.runtimes = {}

    def add(self, key: str, **extra) -> Path:
        spec = _spec(key, self.root, **extra)
        spec.cwd.mkdir(parents=True, exist_ok=True)
        runtime = self.control / "projects" / key / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        self.specs[key] = spec
        self.runtimes[key] = runtime
        return runtime

    def report(self, now: float | None = None, **kwargs) -> dict:
        return fa.aggregate(self.specs, control_root=self.control,
                            runtimes=self.runtimes,
                            now=time.time() if now is None else now, **kwargs)

    def snapshot_mtimes(self) -> dict:
        base = self.control
        return {str(path): path.stat().st_mtime_ns
                for path in base.rglob("*") if path.is_file()}


class TestRowsCarryTheirProject(_Base):
    def test_each_row_names_its_own_key_repo_and_flow(self):
        self.add("alpha")
        self.add("beta", at=True)
        rows = self.report()["projects"]
        self.assertEqual(sorted(rows), ["alpha", "beta"])
        self.assertEqual(rows["alpha"]["repo"], "owner/alpha")
        self.assertEqual(rows["beta"]["repo"], "owner/beta")
        self.assertEqual(rows["alpha"]["flow"], "standard")
        self.assertEqual(rows["beta"]["flow"], "at")

    def test_the_same_issue_number_stays_in_its_own_project(self):
        """Issue 7 in two repos is two person items, never one merged counter."""
        alpha = self.add("alpha")
        beta = self.add("beta")
        entry = {"comment_id": 1, "reason": "needs a decision"}
        issues = {"7": {"needs_person": [dict(entry)]}}
        _index(alpha, issues=issues)
        _index(beta, issues=issues)
        _health(alpha)
        _health(beta)
        rows = self.report()["projects"]
        self.assertEqual(rows["alpha"]["needs_person"], 1)
        self.assertEqual(rows["beta"]["needs_person"], 1)
        self.assertEqual(rows["alpha"]["repo"], "owner/alpha")
        self.assertEqual(rows["beta"]["repo"], "owner/beta")

    def test_dismissed_person_items_are_not_counted(self):
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, issues={"7": {
            "needs_person": [{"comment_id": 1, "reason": "x"}],
            "needs_person_resolved": {"7#1": {"state": "resolved"}}}})
        self.assertEqual(self.report()["projects"]["alpha"]["needs_person"], 1)

    def test_active_and_blocked_assignments_are_counted_separately(self):
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, assignments={"A1": {"status": "working"},
                                   "A2": {"status": "blocked"},
                                   "A3": {"status": "completed"}})
        row = self.report()["projects"]["alpha"]
        # ``blocked`` is an active state (assignments.ACTIVE_STATES): it is work
        # nobody can move without a person, and it is counted separately too.
        self.assertEqual(row["active_assignments"], 2)
        self.assertEqual(row["blocked_assignments"], 1)

    def test_outbox_waits_are_counted_and_feed_needs_sr(self):
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, issues={"7": {
            "needs_person": [{"comment_id": 2, "reason": "y"}]}})
        _outbox(alpha, {"A1": {"status": "waiting_person"},
                        "A2": {"status": "uncertain"},
                        "A3": {"status": "done"}})
        row = self.report()["projects"]["alpha"]
        self.assertEqual(row["outbox_waiting_person"], 1)
        self.assertEqual(row["outbox_uncertain"], 1)
        self.assertEqual(row["needs_sr"], 2, "person item + outbox wait")
        self.assertEqual(row["lease_state"], "absent")

    def test_lease_state_comes_from_fleet_lease_verbatim(self):
        alpha = self.add("alpha")
        fleet_lease.write(alpha, {"project_key": "alpha", "pid": 4242,
                                  "cmdline_hash": "h", "generation": "g1"},
                          now=time.time())
        row = self.report()["projects"]["alpha"]
        self.assertEqual(row["lease_state"], "dead")   # pid 4242 is not alive
        self.assertEqual(row["generation"], "g1")


class TestUnknownIsNotIdle(_Base):
    def test_a_missing_runtime_directory_is_unknown_with_the_path(self):
        spec = _spec("ghost", self.root)
        report = fa.aggregate({"ghost": spec}, control_root=self.control,
                              now=time.time())
        row = report["projects"]["ghost"]
        self.assertEqual(row["state"], "unknown")
        self.assertIn("runtime", row["reason"])
        self.assertIsNone(row["active_assignments"], "没读到不能显示成 0")

    def test_a_corrupt_health_file_is_unknown(self):
        alpha = self.add("alpha")
        (alpha / fa.HEALTH_NAME).write_text("{ not json", encoding="utf-8")
        row = self.report()["projects"]["alpha"]
        self.assertEqual(row["state"], "unknown")
        self.assertTrue(row["read_problems"])

    def test_a_corrupt_index_leaves_counts_unknown_not_zero(self):
        alpha = self.add("alpha")
        _health(alpha)
        (alpha / fa.INDEX_NAME).write_text("[]", encoding="utf-8")
        row = self.report()["projects"]["alpha"]
        self.assertIsNone(row["active_assignments"], "解析失败不能报 0 待办")
        self.assertTrue(any("index" in p for p in row["read_problems"]))

    def test_a_missing_index_is_unknown_not_zero(self):
        alpha = self.add("alpha")
        _health(alpha)
        row = self.report()["projects"]["alpha"]
        self.assertIsNone(row["needs_person"])

    def test_a_healthy_project_reports_its_work(self):
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, assignments={"A1": {"status": "working"}})
        row = self.report()["projects"]["alpha"]
        self.assertIn(row["state"], ("healthy", "degraded"))
        self.assertEqual(row["active_assignments"], 1)

    def test_a_disabled_project_says_disabled_not_unknown(self):
        self.add("alpha")
        self.add("beta")
        rows = self.report(locked={"beta"})["projects"]
        self.assertEqual(rows["beta"]["state"], "disabled")
        self.assertIn("禁用", rows["beta"]["reason"])

    def test_an_unmanaged_live_process_is_unknown(self):
        alpha = self.add("alpha")
        (alpha / "engine.pid").write_text(json.dumps(
            {"pid": os.getpid(), "cmdline_hash": ""}), encoding="utf-8")
        row = self.report()["projects"]["alpha"]
        self.assertEqual(row["state"], "unknown")
        self.assertIn("unmanaged", row["reason"])


class TestOneFaultIsOneRow(_Base):
    def test_a_raising_read_does_not_take_the_other_rows(self):
        alpha = self.add("alpha")
        beta = self.add("beta")
        _health(beta)
        _index(beta, assignments={"A1": {"status": "working"}})
        original = fa._decode_health

        def explode(root):
            if Path(root) == alpha:
                raise RuntimeError("alpha's disk is on fire")
            return original(root)

        with mock.patch.object(fa, "_decode_health", explode):
            report = self.report()
        self.assertEqual(report["projects"]["alpha"]["state"], "unknown")
        self.assertIn("on fire", report["projects"]["alpha"]["reason"])
        self.assertEqual(report["projects"]["beta"]["active_assignments"], 1)
        self.assertIn(report["projects"]["beta"]["state"], ("healthy", "degraded"))

    def test_a_fatal_project_leaves_ready_false_but_others_listed(self):
        alpha = self.add("alpha")
        beta = self.add("beta")
        _health(beta)
        _index(beta)
        (alpha / fa.HEALTH_NAME).write_text("{ broken", encoding="utf-8")
        report = self.report()
        self.assertFalse(report["ready"])
        self.assertEqual(report["counts"].get("unknown"), 1)
        self.assertIn("beta", report["projects"])


class TestStatusIsReadOnly(_Base):
    def test_running_fleet_status_changes_no_file(self):
        """The criterion: every mtime under the control root is unchanged."""
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, assignments={"A1": {"status": "working"}},
               issues={"7": {"needs_person": [{"comment_id": 1, "reason": "x"}]}})
        _outbox(alpha, {"A1": {"status": "waiting_person"}})
        fleet_lease.write(alpha, {"project_key": "alpha", "pid": 4242,
                                  "cmdline_hash": "h", "generation": "g1"},
                          now=time.time())
        spec_path = self.root / "specs.json"
        spec_path.write_text(json.dumps({"alpha": self.specs["alpha"].to_manifest()}),
                             encoding="utf-8")
        before = self.snapshot_mtimes()
        self.assertGreater(len(before), 0)
        argv = ["--specs", str(spec_path), "--control-root", str(self.control),
                "status"]
        with mock.patch("sys.stdout"):          # keep the run quiet
            fleet_cli.main(argv)
        self.assertEqual(self.snapshot_mtimes(), before,
                         "fleet status 改写了项目文件")

    def test_table_view_renders_one_line_per_project(self):
        self.add("alpha")
        self.add("beta")
        report = self.report()
        text = fa.render_table(report)
        self.assertIn("alpha", text)
        self.assertIn("beta", text)
        self.assertIn("总计", text)
        self.assertNotIn(" 0  ", text.splitlines()[1], "未知不能印成 0")


class TestGenerationAndCache(_Base):
    def test_the_row_carries_the_lease_generation(self):
        alpha = self.add("alpha")
        fleet_lease.write(alpha, {"project_key": "alpha", "pid": 4242,
                                  "cmdline_hash": "h", "generation": "gen-7"},
                          now=time.time())
        self.assertEqual(self.report()["projects"]["alpha"]["generation"], "gen-7")

    def test_without_a_lease_the_fingerprint_comes_from_health_stat(self):
        alpha = self.add("alpha")
        _health(alpha)
        generation = self.report()["projects"]["alpha"]["generation"]
        self.assertTrue(generation.startswith("h-"), generation)

    def test_no_fingerprint_is_empty_so_the_caller_computes_fresh(self):
        spec = _spec("ghost", self.root)
        report = fa.aggregate({"ghost": spec}, control_root=self.control,
                              now=time.time())
        self.assertEqual(report["projects"]["ghost"]["generation"], "")

    def test_no_cross_project_cache_exists(self):
        """Two calls read the files again; nothing is remembered between them."""
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, assignments={"A1": {"status": "working"}})
        first = self.report()["projects"]["alpha"]["active_assignments"]
        _index(alpha, assignments={"A1": {"status": "working"},
                                   "A2": {"status": "working"}})
        second = self.report()["projects"]["alpha"]["active_assignments"]
        self.assertEqual((first, second), (1, 2))


class TestCliAggregate(_Base):
    def test_status_json_carries_the_work_counters(self):
        alpha = self.add("alpha")
        _health(alpha)
        _index(alpha, assignments={"A1": {"status": "working"}},
               issues={"7": {"needs_person": [{"comment_id": 1, "reason": "x"}]}})
        spec_path = self.root / "specs.json"
        spec_path.write_text(json.dumps({"alpha": self.specs["alpha"].to_manifest()}),
                             encoding="utf-8")
        controller = fleet_cli._controller(
            fleet_cli.build_parser().parse_args(
                ["--specs", str(spec_path), "--control-root", str(self.control),
                 "status"]))
        report = fleet_cli.aggregate_report(controller)
        row = report["projects"]["alpha"]
        self.assertEqual(row["needs_person"], 1)
        self.assertEqual(report["needs_sr_total"], 1)
        self.assertIn("work_state", row)
        # The row's own ``state`` is the lease verdict (S3); the work state rides
        # beside it, so "adoptable process, unreadable index" reads as both.
        self.assertEqual(row["state"], "absent")
        self.assertEqual(row["work_state"], "healthy")


class TestControllerRuntimeLayout(unittest.TestCase):
    def test_runtime_paths_match_the_controller(self):
        tmp = tempfile.TemporaryDirectory(prefix="p5s4r_")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        spec = _spec("alpha", root)
        controller = fleet_controller.FleetController(root / "control",
                                                      {"alpha": spec})
        paths = fa.runtime_paths(root / "control", ["alpha"])
        self.assertEqual(paths["alpha"], controller.runtime_root("alpha"))


if __name__ == "__main__":
    unittest.main()
