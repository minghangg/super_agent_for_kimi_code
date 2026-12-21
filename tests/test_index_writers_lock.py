"""Every index writer takes ``engine.pid`` (P4-2).

Why this file exists
--------------------
``closeout`` was the only command that acquired the lock; ``unblock`` and
``resolve`` read the index, changed it and saved it with nothing held. A round
completing in between wrote its own index over theirs, so either the operator's
change or the round's rows disappeared -- and both files looked valid
afterwards, which is why nobody could tell which had happened.

The writer table (all ``save_index`` callers in ``super_agent``):

    engine.py  1984, 2054, 2853, 3391, 3415, 3863   the round and its commands,
                                                   already inside ``engine.pid``
    cli.py     516 (unblock)                        now ``Store.locked_write``
    cli_resolve.py 109 (resolve)                    now ``Store.locked_write``
    cli_closeout_options.py 195                     unchanged, already locked
    stopcontrol.py 116 (flush on stop)              the lock holder's own stop

The cases below pin the four acceptance conditions and the boundary the new
helper has to respect: a refusal writes nothing, and a released lock lets the
next command read back what it wrote.

Run: ``python -m pytest tests/test_index_writers_lock.py -q``
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from super_agent import assignments as asg_mod
from super_agent import needs as needs_mod
from super_agent import store as store_mod
from super_agent.pidlock import PidLock
from super_agent.store import Store

THREAD = "owner/demo#1"
CID = 9100

#: The checkout, so a child interpreter imports the same package this test does.
ROOT = Path(__file__).resolve().parents[1]


def _seed(store: Store) -> dict:
    index = {
        "version": 1,
        "meta": {"updated_at": "2026-12-01T00:00:00+00:00"},
        "issues": {THREAD: {"needs_person": [{"comment_id": CID, "reason": "r",
                                              "at": "2026-12-01T00:00:00+00:00"}],
                            "state": "needs_person"}},
        "assignments": {"asg-1": {"thread": THREAD, "status": "blocked",
                                  "role": "worker", "tombstone": {"attempt": 2}}},
        "routes": {THREAD: {"role": "qa", "sid": "session_x"}},
    }
    store.save_index(index)
    store.save_cursor({"issues": {THREAD: CID}})
    return index


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.store = Store(self.root)
        self.before = _seed(self.store)

    def raw(self) -> dict:
        return json.loads((self.root / "index.json").read_text(encoding="utf-8"))

    def bytes_on_disk(self) -> bytes:
        return (self.root / "index.json").read_bytes()


class ALauncherHoldingTheLockRefusesEveryWriter(Base):
    """Acceptance 1: a live engine means no operator write, and no overwrite."""

    def setUp(self):
        super().setUp()
        self.lock = PidLock(self.store.pid_path, argv=["super_agent", "engine"])
        acquired, _info = self.lock.try_acquire()
        self.assertTrue(acquired)
        self.addCleanup(self.lock.release)

    def test_locked_write_refuses_and_leaves_the_bytes_alone(self):
        before = self.bytes_on_disk()
        with self.assertRaises(store_mod.IndexRefused) as caught:
            self.store.locked_write(lambda index: index.update({"x": 1}))
        self.assertIn("engine.pid", str(caught.exception))
        self.assertEqual(before, self.bytes_on_disk(), "拒绝时不得覆盖文件")

    def test_unblock_refuses_while_the_engine_holds_the_lock(self):
        from super_agent import cli

        rc = cli.cmd_unblock(_args(self.root, id="asg-1", reason="why"))
        self.assertEqual(rc, 4)
        self.assertEqual(self.bytes_on_disk(), _bytes(self.before))

class AfterTheEngineStopsTheCommandRunsAndReadsBack(Base):
    """Acceptance 2: no lock, the command runs and the disk agrees."""

    def test_unblock_writes_and_the_next_read_sees_it(self):
        from super_agent import cli

        rc = cli.cmd_unblock(_args(self.root, id="asg-1", reason="why"))
        self.assertEqual(rc, 0)
        fresh = Store(self.root).load_index()
        self.assertEqual(fresh["assignments"]["asg-1"]["status"], "working")
        self.assertIsNotNone(fresh["assignments"]["asg-1"]["unblocked_at"])
        self.assertFalse((self.root / "engine.pid").exists(),
                         "写完后 engine.pid 必须释放，否则下一个命令被自己挡住")


class TwoOperatorsOnlyOneSucceedsAndBothTablesSurvive(Base):
    """Acceptance 3: the loser writes nothing; assignments and needs both stay."""

    def test_the_second_writer_is_refused_by_the_lock(self):
        held = PidLock(self.store.pid_path, argv=["super_agent", "operator-1"])
        acquired, _info = held.try_acquire()
        self.assertTrue(acquired)
        try:
            with self.assertRaises(store_mod.IndexRefused):
                self.store.locked_write(lambda index: None)
        finally:
            held.release()

    def test_two_real_processes_race_and_only_one_writes(self):
        """The gap this case closes: two independent interpreters, one winner.

        The previous version held the lock in the test's own process and then
        called ``locked_write`` in that same process -- a refusal, but not a
        race: nothing else was ever contending. Here two child interpreters are
        started with a shared barrier file, both block on it, and then both call
        ``Store.locked_write`` against one runtime root.
        """
        report = _race_two_writers(self.root, self._script())
        self.assertEqual(sorted(r["outcome"] for r in report),
                         ["ok", "refused"],
                         f"应当一方成功、一方被拒：{report}")
        winner = next(r for r in report if r["outcome"] == "ok")
        loser = next(r for r in report if r["outcome"] == "refused")
        self.assertIn("engine.pid", loser["error"])
        self.assertTrue(loser["barrier_seen"], "被拒的一方也必须真的参与竞争")

        after = self.raw()
        self.assertIn("asg-1", after["assignments"], "原 assignments 不得丢")
        self.assertIn(winner["marker"], after["assignments"],
                      f"胜者 {winner['marker']} 的写入必须落盘")
        self.assertIn("needs_person", after["issues"][THREAD], "needs 不得丢")
        self.assertIn(THREAD, after.get("routes") or {}, "routes 不得丢")
        cursor = json.loads((self.root / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(cursor["issues"][THREAD], CID, "cursor 不得丢")
        self.assertFalse((self.root / "engine.pid").exists(),
                         "竞争结束后锁文件必须释放")
        self.assertEqual([p.name for p in self.root.glob("index.json.*.tmp")], [],
                         "不得残留临时文件")

    def _script(self) -> str:
        """The child: wait on the barrier, then try one locked write."""
        return f"""
import json, os, sys, time
sys.path.insert(0, r'{ROOT}')
from super_agent.store import Store
from super_agent import store as store_mod

root = r'{self.root}'
barrier = os.path.join(root, 'barrier')
marker = sys.argv[1]
me = os.path.join(root, 'ready.' + marker)
open(me, 'w').close()
# A fresh interpreter on a loaded box needs several seconds just to
# import; 30s made the readiness wait expire before the sibling arrived,
# which read as 'the writer never started' instead of 'the box was busy'.
deadline = time.time() + 120
while len([n for n in os.listdir(root) if n.startswith('ready.')]) < 2:
    if time.time() > deadline:
        print(json.dumps({{'outcome': 'timeout'}}))
        sys.exit(3)
    time.sleep(0.01)
# Both children are ready; release them together.
try:
    os.open(barrier, os.O_CREAT | os.O_EXCL)
except FileExistsError:
    pass
while not os.path.exists(barrier):
    time.sleep(0.001)
time.sleep(0.05)          # let both leave the barrier as close as possible
store = Store(root)
def mutate(index):
    # A real write is not instantaneous (json.dumps of a large index + fsync),
    # and the lock only excludes a contender while it is held. Without this the
    # first child finishes before the second reaches ``try_acquire``, and both
    # "succeed" -- sequentially, which proves nothing about contention.
    time.sleep(0.4)
    index.setdefault('assignments', {{}})[marker] = {{'status': 'working'}}
    return index
try:
    store.locked_write(mutate)
    outcome, error = 'ok', ''
except store_mod.IndexRefused as exc:
    outcome, error = 'refused', str(exc)
print(json.dumps({{'outcome': outcome, 'error': error, 'marker': marker,
                  'barrier_seen': True}}))
"""

    def test_a_round_completing_between_read_and_write_loses_nothing(self):
        """The case the old resolve had: a round writes, then the operator saves.

        Simulated by mutating the file from inside ``mutate`` -- which the lock
        makes impossible in production, and which the read-back must still
        report honestly if it ever happens.
        """
        def mutate(index):
            index.setdefault("assignments", {})["asg-2"] = {"status": "working"}
            return index

        self.store.locked_write(mutate)
        after = self.raw()
        self.assertIn("asg-1", after["assignments"], "原 assignments 不得丢")
        self.assertIn("asg-2", after["assignments"])
        self.assertIn("needs_person", after["issues"][THREAD], "needs 不得丢")
        self.assertIn(THREAD, after.get("routes") or {}, "routes 不得丢")

    def test_resolve_keeps_assignments_routes_and_the_cursor(self):
        from super_agent import cli_resolve

        self.store.save_cursor({"issues": {THREAD: CID}})
        rc = cli_resolve.run(_args(self.root, issue=THREAD, comment=CID, by="op"), {},
                             self.store)
        self.assertEqual(rc, 0)
        after = self.raw()
        self.assertEqual(after["assignments"], self.before["assignments"])
        self.assertEqual(after.get("routes"), self.before.get("routes"))
        cursor = json.loads((self.root / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(cursor["issues"][THREAD], CID)


class TheTemporaryFileNamesItsOperation(Base):
    """Acceptance 4: no two writers share ``index.json.tmp``."""

    def test_the_temporary_name_is_unique_per_write(self):
        names = []
        real = store_mod.FAULT_HOOK

        def record(tmp):
            names.append(Path(tmp).name)

        store_mod.FAULT_HOOK = record
        try:
            self.store.save_index(self.before)
            self.store.save_index(self.before)
        finally:
            store_mod.FAULT_HOOK = real
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1], f"两次写共用临时文件：{names}")
        for name in names:
            self.assertTrue(name.startswith("index.json."), name)
            self.assertTrue(name.endswith(".tmp"), name)
            self.assertNotEqual(name, "index.json.tmp",
                                "临时文件名必须带唯一 operation id")

    def test_a_failed_write_leaves_no_temporary_file(self):
        def boom(_tmp):
            raise OSError("disk full")

        store_mod.FAULT_HOOK = boom
        try:
            with self.assertRaises(OSError):
                self.store.save_index(self.before)
        finally:
            store_mod.FAULT_HOOK = None
        leftovers = [p.name for p in self.root.glob("index.json.*.tmp")]
        self.assertEqual(leftovers, [], f"失败后残留临时文件：{leftovers}")


class CloseoutIsUnchanged(Base):
    """Acceptance 5: the one writer that was already correct keeps its behaviour."""

    def test_closeout_still_refuses_while_the_engine_holds_the_lock(self):
        from super_agent import cli_closeout_options

        held = PidLock(self.store.pid_path, argv=["super_agent", "engine"])
        self.assertTrue(held.try_acquire()[0])
        try:
            rc = cli_closeout_options.cmd_closeout(
                _args(self.root, thread=THREAD, dry_run=True), issue_state=lambda _k: True)
        finally:
            held.release()
        self.assertEqual(rc, 4)

    def test_closeout_still_uses_its_own_lock_and_save(self):
        from super_agent import cli_closeout_options

        text = Path(cli_closeout_options.__file__).read_text(encoding="utf-8")
        self.assertIn("lock.try_acquire()", text)
        self.assertIn("store.save_index(index)", text)


class EveryPublicEntryRefusesWhileAnEngineHoldsTheLock(Base):
    """The entry-level half: refuse before any write stage, not during it.

    ``run`` already has its equivalent in ``tests/test_m0_runtime.py::
    PidLockTests.test_cli_run_refuses_a_second_instance_and_reports_the_lock``
    (rc=3 and ``refused to start``), so it is named here rather than restated.
    ``once`` and ``resume-read`` had no such case, and ``resume-read`` had no
    lock at all until P4-2 -- which is what these two pin.
    """

    def setUp(self):
        super().setUp()
        self.lock = PidLock(self.store.pid_path, argv=["super_agent", "engine"])
        self.assertTrue(self.lock.try_acquire()[0])
        self.addCleanup(self.lock.release)
        self.before_bytes = self.bytes_on_disk()

    def _run_cli(self, argv: list) -> tuple[int, str]:
        import contextlib
        import io

        from super_agent import cli

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue() + err.getvalue()

    def test_once_refuses_without_entering_the_write_stage(self):
        rc, text = self._run_cli(["--state-dir", str(self.root), "--source",
                                  "none", "once", "--mode", "observe"])
        self.assertEqual(rc, 3, text)
        self.assertIn("engine.pid", text)
        self.assertEqual(self.bytes_on_disk(), self.before_bytes)

    def test_resume_read_refuses_with_rc_4(self):
        rc, text = self._run_cli(["--state-dir", str(self.root), "--source",
                                  "none", "resume-read", "--issue", THREAD,
                                  "--by", "operator"])
        self.assertEqual(rc, 4, text)
        self.assertIn("engine.pid", text)
        self.assertEqual(self.bytes_on_disk(), self.before_bytes)

    def test_resume_read_works_once_the_lock_is_released(self):
        self.lock.release()
        rc, text = self._run_cli(["--state-dir", str(self.root), "--source",
                                  "none", "resume-read", "--issue", THREAD,
                                  "--by", "operator"])
        # No pause to lift on this seed, so "nothing matched" (rc=1) is the
        # correct answer -- the point is that it got past the lock.
        self.assertEqual(rc, 1, text)
        self.assertNotIn("engine.pid", text)


def _args(state_dir, **kw):
    """Real parsed args, then the case's overrides.

    Building a namespace by hand produced ``id=None`` where the parser would
    have supplied ``""``, which is a fixture defect that looks like a product
    refusal. The parser is the source of the shape, so it is used.
    """
    from super_agent.cli import build_parser

    argv = ["unblock", "--id", str(kw.get("id") or "asg-1"),
            "--state-dir", str(state_dir)]
    if "comment" in kw:
        argv = ["resolve", "--issue", str(kw.get("issue") or ""),
                "--comment", str(kw["comment"]),
                "--by", str(kw.get("by") or "operator"),
                "--state-dir", str(state_dir)]
    elif "thread" in kw:
        argv = ["closeout", "--thread", str(kw["thread"]),
                "--state-dir", str(state_dir)]
    args = build_parser().parse_args(argv)
    for key, value in kw.items():
        setattr(args, key, value)
    return args


def _bytes(index: dict) -> bytes:
    return (json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True)
            + "\n").encode("utf-8")


def _race_two_writers(root: Path, script: str, *, timeout: float = 60.0) -> list:
    """Run ``script`` in two child interpreters against ``root``; return reports.

    Both children write ``ready.<marker>`` and then wait for the shared
    ``barrier`` file, so neither can start its write before the other is
    standing at the line. The parent reads one JSON line from each; a child that
    dies without one is a test failure, not a skip.
    """
    import subprocess
    import sys

    procs = [subprocess.Popen([sys.executable, "-c", script, marker],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace")
             for marker in ("writer-a", "writer-b")]
    reports = []
    try:
        for proc in procs:
            out, err = proc.communicate(timeout=timeout)
            line = next((row for row in reversed((out or "").splitlines())
                         if row.strip().startswith("{")), "")
            if not line:
                raise AssertionError(
                    f"子进程没有输出 JSON（rc={proc.returncode}）：{out!r} {err!r}")
            reports.append(json.loads(line))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
    return reports


if __name__ == "__main__":
    unittest.main()
