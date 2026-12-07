"""Lock and liveness parity, executed for real on whichever platform runs it (#203).

Why a file of its own: #201 batch 2 asks for **the same criteria on both
platforms**, and batch 1 could only prove the POSIX branch by reading it. The
tests here therefore spawn real processes and take real OS locks -- nothing is
mocked out, and nothing is skipped. A run on Windows and a run on Linux execute
the same statements and assert the same outcomes, which is what
``#201``'s "双向对等" means in practice.

Two behaviours are pinned:

* **two processes, one lock** -- the loser is refused, not queued, and gets the
  lock once the winner exits;
* **a killed holder is stale** -- the pid is provably gone, so the lock is taken
  over, and this must not depend on which platform killed it.

The liveness cases use pids whose state is knowable without asking the OS for a
command line: this process (alive) and a reaped child (gone). Asking about a
*refused* handle is covered by mocking in ``tests/test_platform_parts.py``,
because no portable pid is guaranteed to refuse a signal.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import subproc_text

from super_agent import pidlock
from super_agent.platform_parts import filelock, procs

ROOT = Path(__file__).resolve().parent.parent

#: Generous because a child on Windows pays one ``wmic``/CIM probe per
#: ``PidLock`` construction (~1s each, measured). Three of them plus a process
#: start is well under this.
CHILD_START_TIMEOUT_S = 60.0


def _spawn(script: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(script)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **subproc_text.TEXT,
                            cwd=str(ROOT))


def _await_first_line(proc: subprocess.Popen) -> str:
    line = proc.stdout.readline().strip()
    if not line:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise AssertionError(f"child said nothing (rc={proc.poll()}): {stderr}")
    return line


def _drain(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            proc.stdin.write("release\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
    proc.wait(timeout=CHILD_START_TIMEOUT_S)


class TwoProcessesOneByteLock(unittest.TestCase):
    """The lock itself, across a real process boundary."""

    HOLDER = """
        import sys
        sys.path.insert(0, {root!r})
        from super_agent.platform_parts import filelock
        fh = open({path!r}, "a+b")
        fh.write(b"0")
        fh.flush()
        filelock.acquire(fh)
        print("acquired", flush=True)
        sys.stdin.readline()
        filelock.release(fh)
    """

    def test_the_second_holder_is_refused_then_admitted_after_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.lock"
            path.write_bytes(b"0")
            child = _spawn(self.HOLDER.format(root=str(ROOT), path=str(path)))
            try:
                self.assertEqual(_await_first_line(child), "acquired")
                with open(path, "a+b") as mine, self.assertRaises(OSError):
                    filelock.acquire(mine)
                _drain(child)
                self.assertEqual(child.returncode, 0)
                with open(path, "a+b") as mine:
                    filelock.acquire(mine)
                    filelock.release(mine)
                    # Released, so a second handle can take it: the refusal
                    # above was the lock, not a broken file.
                    with open(path, "a+b") as other:
                        filelock.acquire(other)
                        filelock.release(other)
            finally:
                _drain(child)

    def test_acquire_until_gives_up_and_reports_the_os_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.lock"
            path.write_bytes(b"0")
            child = _spawn(self.HOLDER.format(root=str(ROOT), path=str(path)))
            try:
                self.assertEqual(_await_first_line(child), "acquired")
                with open(path, "a+b") as mine, self.assertRaises(OSError):
                    filelock.acquire_until(mine, 0.2)
            finally:
                _drain(child)


class KilledHolderIsTakenOver(unittest.TestCase):
    """Stale takeover after the holder is killed, on either platform."""

    HOLDER = """
        import sys
        sys.path.insert(0, {root!r})
        from super_agent.pidlock import PidLock
        lock = PidLock({path!r})
        ok, info = lock.try_acquire()
        print("acquired" if ok else "refused", flush=True)
        sys.stdin.readline()
    """

    def test_a_hard_killed_holder_leaves_a_lock_the_next_start_takes_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.pid"
            child = _spawn(self.HOLDER.format(root=str(ROOT), path=str(path)))
            try:
                self.assertEqual(_await_first_line(child), "acquired")
                held = pidlock.PidLock(path).read()
                dead_pid = int(held["pid"])
                child.kill()
                child.wait(timeout=CHILD_START_TIMEOUT_S)
                # No cleanup on the way out: the file is what an abnormal exit
                # leaves behind, which is the case takeover exists for.
                self.assertTrue(path.is_file())
                self.assertIs(procs.process_state(dead_pid), False,
                              "a killed child must read as provably gone")

                fresh = pidlock.PidLock(path)
                ok, info = fresh.try_acquire()
                self.assertTrue(ok, f"stale lock was not taken over: {fresh.describe(info)}")
                self.assertTrue(fresh.took_over)
                self.assertEqual(int(info["pid"]), os.getpid())
                fresh.release()
                self.assertFalse(path.exists())
            finally:
                _drain(child)


class LivenessAnswers(unittest.TestCase):
    """The three-state probe, with pids whose state is not a matter of opinion."""

    def test_this_process_is_alive(self):
        self.assertIs(procs.process_state(os.getpid()), True)

    def test_a_reaped_child_is_provably_gone(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait(timeout=CHILD_START_TIMEOUT_S)
        self.assertIs(procs.process_state(child.pid), False,
                      "a pid that has been reaped and waited for is gone")

    def test_a_refused_signal_means_alive_not_gone(self):
        """The #201 r2 P0: ``EPERM`` is "exists, cannot ask", never "gone"."""
        from unittest import mock

        from super_agent.platform_parts import linux

        with mock.patch.object(linux.procs.os, "kill", side_effect=PermissionError()):
            self.assertIs(linux.procs.kill_alive(4321), True)
        with mock.patch.object(linux.procs.os, "kill", side_effect=ProcessLookupError()):
            self.assertIs(linux.procs.kill_alive(4321), False)
        with mock.patch.object(linux.procs.os, "kill", side_effect=OSError("probe broke")):
            self.assertIsNone(linux.procs.kill_alive(4321),
                              "an unknown probe failure is not 'gone'")

    def test_the_two_trees_ask_their_own_probe(self):
        """One selection at import time: each tree asks only its own OS.

        #211 replaced the old ``patch.object(procs, "is_windows")`` seam - there
        is no in-module switch left. The property it protected is asserted
        directly instead: the Windows tree never calls ``os.kill`` (which would
        terminate the target) and the POSIX tree never calls ``OpenProcess``.
        """
        from unittest import mock

        from super_agent.platform_parts import linux, windows

        with mock.patch.object(linux.procs.os, "kill") as kill, \
                mock.patch.object(windows.procs, "openprocess_alive") as win:
            self.assertIs(linux.procs.process_state(1234), True)
        kill.assert_called_once_with(1234, 0)
        win.assert_not_called()

        with mock.patch.object(windows.procs, "openprocess_alive",
                               return_value=True) as win, \
                mock.patch.object(linux.procs.os, "kill") as kill:
            self.assertIs(windows.procs.process_state(1234), True)
        win.assert_called_once_with(1234)
        kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
