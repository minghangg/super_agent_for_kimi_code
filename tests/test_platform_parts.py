"""``platform_parts`` is the only place a platform noun is decided (#201 batch 1).

The batch-1 acceptance is "behaviour unchanged, Windows all green", so these
tests pin the **mechanism**, not the outcome: one switch exists, the moved
primitives behave the same as the copies they replaced, and a host module's
patch seam still reaches the code under test. Nothing here asserts on wording,
which ``rules/charters/session_contract.md`` §9 forbids.
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from super_agent import platform_parts
from super_agent.platform_parts import filelock, linux, procs, windows


class Detect(unittest.TestCase):
    """One switch decides the platform; each tree then answers as a constant.

    #211 split the package, so the old seam (``patch.object(detect.os, "name")``)
    no longer exists: ``detect`` is chosen at import time and each copy answers
    its own value. The same two answers are asserted here, asked of the tree that
    owns them, plus the selection that used to be the ``os.name`` read.
    """

    def test_each_tree_answers_its_own_platform(self):
        self.assertTrue(windows.is_windows())
        self.assertEqual(windows.platform_name(), "windows")
        self.assertFalse(linux.is_windows())
        self.assertEqual(linux.platform_name(), "posix")

    def test_the_package_selects_the_tree_for_this_host(self):
        """The selector follows ``sys.platform``; the answer follows the tree.

        Reading the same signal the implementation reads (``sys.platform``, not
        ``os.name``) is what lets this case be meaningful under a forced
        ``sys.platform`` as well as on a real host: both spellings agree on every
        supported platform, and the assertion fails loudly if the selector ever
        starts reading a different one.
        """
        import sys

        expected = "windows" if sys.platform == "win32" else "linux"
        self.assertEqual(platform_parts._impl.__name__.rsplit(".", 1)[-1], expected)
        self.assertIs(platform_parts.is_windows(), expected == "windows")
        self.assertIs(platform_parts.detect, platform_parts._impl.detect)


class Liveness(unittest.TestCase):
    def test_this_process_is_alive(self):
        self.assertIs(procs.process_state(os.getpid()), True)
        self.assertTrue(procs.process_alive(os.getpid()))

    def test_an_impossible_pid_is_gone_not_unknown(self):
        self.assertIs(procs.process_state(0), False)
        self.assertIs(procs.process_state(-1), False)
        self.assertIs(procs.process_state("not-a-pid"), False)

    def test_kill_alive_returns_unknown_when_the_probe_itself_fails(self):
        with mock.patch.object(linux.procs.os, "kill", side_effect=OSError("nope")):
            self.assertIsNone(linux.procs.kill_alive(4321),
                              "a probe failure is not 'gone'")

    def test_kill_alive_treats_permission_as_alive(self):
        with mock.patch.object(linux.procs.os, "kill", side_effect=PermissionError()):
            self.assertIs(linux.procs.kill_alive(4321), True,
                          "the pid exists; we just may not signal it")

    def test_process_alive_collapses_unknown_to_false(self):
        with mock.patch.object(procs, "process_state", return_value=None):
            self.assertFalse(procs.process_alive(4321))


class RefusedHandleIsNotADeadPid(unittest.TestCase):
    """QA P0 on #201: ``err=5`` is "exists, may not ask", not "gone".

    The measured symptom: 136 of 518 live pids on the reporting machine were
    read as dead, and ``pidlock.is_stale`` then took over a running engine's
    lock. Each error code gets its own case so a future simplification cannot
    merge them again without turning one of these red.
    """

    def _open_process_with_error(self, error: int):
        """``openprocess_alive`` against a kernel32 whose OpenProcess fails.

        ``create=True`` on both patches is what makes this run on Linux (#203).
        ``ctypes.WinDLL`` and ``ctypes.get_last_error`` are defined only under
        ``if _os.name == "nt"`` in ``ctypes/__init__.py``, so ``patch.object``
        without ``create`` raises ``AttributeError`` before the case body runs --
        which would make the criterion "green with zero skips on Ubuntu"
        unsatisfiable for the very test that pins the #201 r2 P0.
        """
        import ctypes

        kernel32 = mock.MagicMock()
        kernel32.OpenProcess.return_value = None
        with mock.patch.object(ctypes, "WinDLL", return_value=kernel32,
                               create=True), \
                mock.patch.object(ctypes, "get_last_error",
                                  return_value=error, create=True):
            return windows.procs.openprocess_alive(4)

    def test_access_denied_means_alive(self):
        self.assertIs(self._open_process_with_error(5), True,
                      "pid 4 exists; tasklist lists it, OpenProcess is refused")

    def test_invalid_parameter_means_gone(self):
        self.assertIs(self._open_process_with_error(87), False)

    def test_any_other_error_means_unknown(self):
        self.assertIsNone(self._open_process_with_error(6),
                          "unexpected code must not be guessed either way")


class TasklistKeepsTheThirdAnswer(unittest.TestCase):
    """QA P1 on #201: the fallback must not turn "could not ask" into "gone".

    #203 r3: ``test_the_chain_propagates_unknown_from_both_probes`` used to mock
    only the two Windows probes, so on Linux the assertion read ``False`` and the
    ubuntu run failed 1 of 59. The *test* was Windows-shaped, not the
    implementation: ``process_state``'s contract is "``None`` means no probe
    could tell", and each platform reaches that answer through its own probe. So
    both branches are asserted here, each one with the probe it actually uses.
    Neither is skipped -- a skip would satisfy "zero skips" while proving
    nothing, which is the form #201 §6 forbids.
    """

    def test_a_failed_spawn_is_unknown(self):
        with mock.patch.object(windows.procs.subprocess, "run",
                               side_effect=OSError("spawn failed")):
            self.assertIsNone(windows.procs.tasklist_alive(4321))

    def test_no_such_task_is_false(self):
        done = mock.Mock(stdout='"no tasks are running"\r\n')
        with mock.patch.object(windows.procs.subprocess, "run", return_value=done):
            self.assertIs(windows.procs.tasklist_alive(4321), False)

    def test_the_chain_propagates_unknown_from_both_probes(self):
        """Windows: ``openprocess`` cannot tell, ``tasklist`` cannot either."""
        with mock.patch.object(windows.procs, "openprocess_alive",
                               return_value=None), \
                mock.patch.object(windows.procs, "tasklist_alive",
                                  return_value=None):
            self.assertIsNone(windows.procs.process_state(4321))

    def test_the_posix_probe_keeps_the_third_answer(self):
        """POSIX: ``os.kill`` failing to answer is "unknown", not "gone".

        ``kill_alive`` already maps a bare ``OSError`` to ``None``; this pins the
        whole path, so a future change that rewrote ``process_state``'s POSIX
        branch as ``process_state = kill_alive(...) is True`` would turn "could
        not ask" into "dead" and be caught. ``Error`` rather than
        ``ProcessLookupError``/``PermissionError`` on purpose: those two already
        have their own meanings (gone / alive) and are covered in
        ``tests/test_iss203_posix_locks.py``.
        """
        with mock.patch.object(linux.procs.os, "kill",
                               side_effect=OSError("probe broke")):
            self.assertIsNone(linux.procs.process_state(4321))
            self.assertIsNone(linux.procs.kill_alive(4321))

    def test_the_posix_probe_still_says_gone_for_a_missing_pid(self):
        """The other side of the same branch, so the pair cannot drift."""
        with mock.patch.object(linux.procs.os, "kill",
                               side_effect=ProcessLookupError):
            self.assertIs(linux.procs.process_state(4321), False)


class Cmdline(unittest.TestCase):
    def test_proc_cmdline_reads_slash_proc_when_it_exists(self):
        if not Path("/proc/self/cmdline").exists():
            # No /proc on this host (Windows, or a POSIX kernel built without
            # it): the probe must answer None rather than raise.
            self.assertIsNone(procs.proc_cmdline(os.getpid()))
            return
        text = procs.proc_cmdline(os.getpid())
        self.assertIsInstance(text, str)
        self.assertTrue(text.strip())

    def test_proc_cmdline_answers_none_when_the_pid_is_absent(self):
        self.assertIsNone(procs.proc_cmdline(0))

    def test_wmic_parses_the_value_line(self):
        done = mock.Mock(stdout="CommandLine=python -m x.exe\r\n\r\n")
        with mock.patch.object(windows.procs.subprocess, "run", return_value=done):
            self.assertEqual(windows.procs.wmic_cmdline(11), "python -m x.exe")

    def test_wmic_answers_none_when_no_value_line_is_present(self):
        done = mock.Mock(stdout="\r\n")
        with mock.patch.object(windows.procs.subprocess, "run", return_value=done):
            self.assertIsNone(windows.procs.wmic_cmdline(11))

    def test_cim_collapses_whitespace(self):
        done = mock.Mock(stdout="  python   -m  x  \n")
        with mock.patch.object(windows.procs.subprocess, "run", return_value=done):
            self.assertEqual(windows.procs.cim_cmdline(11), "python -m x")

    def test_a_failed_probe_is_none_not_empty_string(self):
        with mock.patch.object(windows.procs.subprocess, "run",
                               side_effect=OSError("spawn failed")):
            self.assertIsNone(windows.procs.cim_cmdline(11))


class ByteLock(unittest.TestCase):
    def test_acquire_then_release_round_trips(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.lock"
            with open(path, "a+b") as fh:
                fh.write(b"0")
                fh.flush()
                filelock.acquire(fh)
                filelock.release(fh)
            # The handle is closed by the ``with`` above: Windows refuses to
            # delete a file another handle holds open (``WinError 32``), so the
            # temp dir cannot clean up otherwise.

    def test_a_second_handle_cannot_take_the_same_byte(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.lock"
            with open(path, "a+b") as first, open(path, "a+b") as second:
                first.write(b"0")
                first.flush()
                filelock.acquire(first)
                try:
                    with self.assertRaises(OSError):
                        filelock.acquire(second)
                finally:
                    filelock.release(first)


class HostForwarders(unittest.TestCase):
    """Every moved name must still be patchable on the module that calls it."""

    def test_a_live_but_unreadable_holder_is_not_taken_over(self):
        """QA P0 on #201, end to end: the lock must not be handed to a second engine.

        The recorded pid exists but no probe can tell - the state a refused
        ``OpenProcess`` produced before the fix. ``is_stale`` must answer no:
        taking over there is how a second engine starts next to a live one.
        """
        import json
        import tempfile

        from super_agent import pidlock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.pid"
            path.write_text(json.dumps({"pid": 4, "started_at": "t",
                                        "cmdline_hash": "deadbeef"}),
                            encoding="utf-8")
            lock = pidlock.PidLock(path)
            with mock.patch.object(pidlock, "process_state", return_value=None):
                self.assertFalse(lock.is_stale())

    def test_a_provably_gone_holder_is_stale(self):
        import json
        import tempfile

        from super_agent import pidlock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.pid"
            path.write_text(json.dumps({"pid": 4, "started_at": "t",
                                        "cmdline_hash": "deadbeef"}),
                            encoding="utf-8")
            lock = pidlock.PidLock(path)
            with mock.patch.object(pidlock, "process_state", return_value=False):
                self.assertTrue(lock.is_stale())

    def test_pidlock_forwarders_reach_the_platform_layer(self):
        """``pidlock._wmic_cmdline`` forwards to the tree that owns ``wmic``.

        ``pidlock._procs`` is ``platform_parts.procs``, which is the *selected*
        tree - ``linux.procs`` on POSIX, and that tree deliberately has no
        ``wmic_cmdline`` (it is a Windows command). The forwarder is only reached
        when ``is_windows()`` is true, so the seam under test is "pidlock calls
        the platform layer", and the Windows tree is the platform layer it can
        call. Patching ``_procs`` says exactly that, on either host.
        """
        from super_agent import pidlock

        with mock.patch.object(pidlock, "_procs", windows.procs), \
                mock.patch.object(windows.procs, "wmic_cmdline",
                                  return_value="from platform") as wmic:
            self.assertEqual(pidlock._wmic_cmdline(7), "from platform")
        wmic.assert_called_once_with(7)

    def test_pidlock_probe_order_is_wmic_then_cim(self):
        from super_agent import pidlock

        calls = []

        def fake_wmic(pid):
            calls.append("wmic")

        def fake_cim(pid):
            calls.append("cim")
            return "python -m x"

        with mock.patch.object(pidlock, "_wmic_cmdline", fake_wmic), \
                mock.patch.object(pidlock, "_cim_cmdline", fake_cim), \
                mock.patch.object(platform_parts, "is_windows", return_value=True):
            self.assertEqual(pidlock._probe_cmdline(7), "python -m x")
        self.assertEqual(calls, ["wmic", "cim"])

    def test_decide_watch_pid_alive_forwarder_is_patchable(self):
        from super_agent import decide_watch

        with mock.patch.object(decide_watch, "_pid_alive", return_value=True) as it:
            self.assertTrue(decide_watch._pid_alive(7))
        it.assert_called_once_with(7)

    def test_probes_quiet_kwargs_still_answers_through_probes(self):
        """The forwarder reaches the selected tree, whichever tree that is.

        Both halves are asserted against the tree the selector picked, so the
        case means the same thing on either host (and under a forced
        ``sys.platform``): Windows answers the console-hiding dict, POSIX
        answers ``{}``. Reading ``os.name`` here would answer a different
        question from the one the implementation asks.
        """
        from super_agent.engine_parts import probes

        kwargs = probes.quiet_subprocess_kwargs()
        if platform_parts.is_windows():
            self.assertIn("creationflags", kwargs)
            self.assertIn("startupinfo", kwargs)
        else:
            self.assertEqual(kwargs, {})


class SignalPid(unittest.TestCase):
    """``signal_pid(pid)`` on both trees: one signature, two channels.

    Nothing here signals a real process. ``os.kill`` is patched on the tree under
    test, so the assertions are about *which pid* and *which constant* the code
    would deliver, and about what it answers when the delivery raises. A live
    target would make the case about this machine, not about the code.
    """

    def test_both_trees_promise_the_same_signature(self):
        import inspect

        self.assertEqual(inspect.signature(windows.signal_pid),
                         inspect.signature(linux.signal_pid))
        self.assertEqual(list(inspect.signature(linux.signal_pid).parameters),
                         ["pid"])

    def test_posix_delivers_sigterm_to_the_pid_it_was_given(self):
        import signal

        with mock.patch.object(linux.subproc.os, "kill") as kill:
            sent, why = linux.signal_pid(4321)
        self.assertTrue(sent, why)
        self.assertEqual(why, "SIGTERM")
        kill.assert_called_once_with(4321, signal.SIGTERM)

    def test_posix_reports_the_error_instead_of_raising(self):
        with mock.patch.object(linux.subproc.os, "kill",
                               side_effect=ProcessLookupError(3, "no such process")):
            sent, why = linux.signal_pid(4321)
        self.assertFalse(sent)
        self.assertIn("ProcessLookupError", why)
        self.assertIn("SIGTERM", why)

    def test_posix_refuses_a_pid_that_is_not_a_number(self):
        with mock.patch.object(linux.subproc.os, "kill") as kill:
            sent, why = linux.signal_pid("not-a-pid")  # type: ignore[arg-type]
        self.assertFalse(sent)
        self.assertIn("ValueError", why)
        kill.assert_not_called()

    def test_windows_raises_ctrl_break_on_the_pid_not_a_hard_kill(self):
        """The console event, on the pid's group; never ``SIGKILL``/``SIGTERM``.

        The event constant is stubbed rather than read, so this case means the
        same thing on a POSIX host (where ``signal`` has no ``CTRL_BREAK_EVENT``)
        and no run skips: the assertion is "whatever the event is, that is what
        was delivered", not "this Python is a particular version".
        """
        import signal

        stub = mock.Mock(CTRL_BREAK_EVENT=99)
        with mock.patch.object(windows.subproc, "signal", stub), \
                mock.patch.object(windows.subproc, "subprocess",
                                  mock.Mock(CREATE_NEW_PROCESS_GROUP=256)), \
                mock.patch.object(windows.subproc.os, "kill") as kill:
            sent, why = windows.signal_pid(4321)
        self.assertTrue(sent, why)
        self.assertEqual(why, "CTRL_BREAK_EVENT")
        kill.assert_called_once_with(4321, 99)
        delivered = kill.call_args.args[1]
        self.assertNotIn(delivered, [getattr(signal, "SIGKILL", None),
                                     getattr(signal, "SIGTERM", None)],
                         "the Windows channel must not become a hard kill")

    def test_windows_reports_the_error_instead_of_raising(self):
        with mock.patch.object(windows.subproc, "signal",
                               mock.Mock(CTRL_BREAK_EVENT=99)), \
                mock.patch.object(windows.subproc, "subprocess",
                                  mock.Mock(CREATE_NEW_PROCESS_GROUP=256)), \
                mock.patch.object(windows.subproc.os, "kill",
                                  side_effect=OSError(5, "access denied")):
            sent, why = windows.signal_pid(4321)
        self.assertFalse(sent)
        self.assertIn("OSError", why)
        self.assertIn("CTRL_BREAK_EVENT", why)

    def test_windows_answers_unavailable_rather_than_falling_back(self):
        """No constant means no channel: refuse, do not substitute a kill."""

        class NoBreakEvent:
            """A ``signal`` module without the console-event constant."""

        with mock.patch.object(windows.subproc, "signal", new=NoBreakEvent()), \
                mock.patch.object(windows.subproc.os, "kill") as kill:
            sent, why = windows.signal_pid(4321)
        self.assertFalse(sent)
        self.assertIn("不可用", why)
        kill.assert_not_called()

    def test_graceful_signal_and_signal_pid_share_the_windows_channel(self):
        """One channel, two entry points: the handle is only a pid carrier."""
        with mock.patch.object(windows.subproc, "signal",
                               mock.Mock(CTRL_BREAK_EVENT=99)), \
                mock.patch.object(windows.subproc, "subprocess",
                                  mock.Mock(CREATE_NEW_PROCESS_GROUP=256)), \
                mock.patch.object(windows.subproc.os, "kill") as kill:
            by_pid = windows.signal_pid(4321)
            by_handle = windows.graceful_signal(mock.Mock(pid=4321))
        self.assertEqual(by_pid, by_handle)
        self.assertEqual(kill.call_count, 2)
        self.assertEqual({call.args for call in kill.call_args_list},
                         {(4321, kill.call_args.args[1])})
    def test_posix_zombie_is_gone_not_alive(self):
        stat = b"4321 (python) Z 1 1 1 0 -1 0"
        with mock.patch.object(linux.procs.Path, "read_bytes", return_value=stat), \
                mock.patch.object(linux.procs.os, "kill") as kill:
            self.assertFalse(linux.procs.process_state(4321))
        kill.assert_not_called()


class Memory(unittest.TestCase):
    def test_total_ram_is_a_positive_number(self):
        from super_agent.platform_parts import memory

        self.assertGreater(memory.total_ram_bytes(), 0)

    def test_the_windows_branch_is_not_taken_on_posix(self):
        """The POSIX tree answers from ``sysconf``, never from ``kernel32``."""
        with mock.patch.object(linux.memory, "_total_ram_bytes",
                               return_value=123) as posix:
            self.assertEqual(linux.memory.total_ram_bytes(), 123)
        posix.assert_called_once_with()

    def test_a_platform_that_cannot_answer_raises_instead_of_zero(self):
        class NoSysconf:
            """A platform whose ``os`` has no ``sysconf`` at all."""

        with mock.patch.object(linux.memory, "os", new=NoSysconf()), \
                self.assertRaises(AttributeError):
            linux.memory.total_ram_bytes()

    def test_the_windows_branch_raises_when_the_os_refuses(self):
        """The other side of the same rule: no zero, a raised error."""
        with mock.patch.object(windows.memory, "_total_ram_bytes",
                               side_effect=OSError("GlobalMemoryStatusEx 返回失败")), \
                self.assertRaises(OSError):
            windows.memory.total_ram_bytes()


class NoSecondOpinion(unittest.TestCase):
    """The point of the batch: one probe, one lock branch, one console switch."""

    #: Every form that spells a platform noun in code. The doc criterion
    #: (``docs/architecture/platforms.md``) lists the same four, and the two
    #: must read one list or the guard is weaker than the rule it enforces.
    #: ``sys.platform`` and ``platform.system()`` were missing until #206: the
    #: documented grep already covered them, so a module could answer "which
    #: platform" without tripping this test.
    PLATFORM_FORMS = ("os.name ==", "os.name !=", "sys.platform",
                      "platform.system()")

    def test_only_the_platform_layer_spells_the_platform_noun(self):
        root = Path(__file__).resolve().parent.parent / "super_agent"
        hits = []
        for path in root.rglob("*.py"):
            if "platform_parts" in path.parts:
                continue
            for number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if any(form in code for form in self.PLATFORM_FORMS):
                    hits.append(f"{path.relative_to(root.parent).as_posix()}:{number}")
        # #203 removed the last one: ``at_cli._alive`` used to spell its own nt
        # branch so ``tests/test_at_cli.py`` could patch ``at_cli.os.name``. The
        # dispatch is now ``platform_parts.process_state``, so the count is zero
        # rather than one, and the next occurrence is a regression either way.
        self.assertEqual(hits, [],
                         "a second platform opinion outside platform_parts")

    def test_the_two_trees_carry_no_platform_switch(self):
        """#211 criterion 2: the implementation trees contain no branch.

        ``detect.py`` on each side answers a constant, so the only spelling of
        ``is_windows`` allowed there is its own definition and re-export. The
        selector in ``platform_parts/__init__.py`` is deliberately outside this
        scan: asking the question once is its whole job.

        Read with ``ast`` rather than by text: a docstring that *explains* the
        name is not a call, and a text scan cannot tell the two apart.
        """
        import ast

        root = Path(__file__).resolve().parent.parent / "super_agent" / "platform_parts"
        hits = []
        for tree in ("windows", "linux"):
            for path in (root / tree).rglob("*.py"):
                source = path.read_text(encoding="utf-8")
                relative = path.relative_to(root).as_posix()
                for node in ast.walk(ast.parse(source)):
                    if isinstance(node, ast.Call) and isinstance(
                            node.func, ast.Name) and node.func.id == "is_windows":
                        hits.append(f"{relative}:{node.lineno}")
                    if isinstance(node, ast.Attribute) and node.attr in (
                            "name", "platform") and getattr(
                            node.value, "id", None) == "os":
                        hits.append(f"{relative}:{node.lineno}")
                    if isinstance(node, ast.Attribute) and node.attr == "platform" \
                            and getattr(node.value, "id", None) == "sys":
                        hits.append(f"{relative}:{node.lineno}")
        self.assertEqual(hits, [], "a platform branch inside an implementation tree")


class PublicApiParity(unittest.TestCase):
    """#211 criterion 1: the two trees promise the same public surface."""

    def _resolve(self, tree, name: str):
        """The callable behind ``name``, looked up module by module.

        The package export is the contract, but a rename inside a submodule would
        leave a stale export behind and a rename in only one tree would leave the
        other tree's signature untouched. Resolving through the submodules as
        well makes both drift cases red instead of green.
        """
        for module in (tree, tree.detect, tree.filelock, tree.memory,
                       tree.procs, tree.subproc):
            if name in getattr(module, "__all__", ()) or hasattr(module, name):
                return getattr(module, name)
        self.fail(f"{name} is promised by {tree.__name__} but defined nowhere")

    def test_both_trees_export_the_same_public_api(self):
        self.assertEqual(set(windows.PUBLIC_API), set(linux.PUBLIC_API))
        self.assertEqual(set(platform_parts.PUBLIC_API), set(windows.PUBLIC_API))

    def test_every_promised_name_exists_with_the_same_signature(self):
        import inspect

        for name in windows.PUBLIC_API:
            with self.subTest(name=name):
                win = self._resolve(windows, name)
                lin = self._resolve(linux, name)
                self.assertEqual(
                    inspect.signature(win), inspect.signature(lin),
                    f"{name} has diverged between the trees")
                self.assertTrue(callable(win))


    def test_the_dangerous_probe_is_posix_only(self):
        """#211 criterion 7: ``os.kill(pid, 0)`` must never reach Windows.

        This is the one asymmetry worth a dedicated case: importing
        ``kill_alive`` under Windows is not a naming drift, it is a loaded gun.
        The criterion is about the *directory*, not just the package export, so
        the check is textual - a definition inside ``windows/`` fails even if
        nobody re-exports it.
        """
        self.assertTrue(hasattr(linux, "kill_alive"))
        self.assertFalse(hasattr(windows, "kill_alive"))
        self.assertNotIn("kill_alive", windows.__all__)
        tree = Path(__file__).resolve().parent.parent / "super_agent" / "platform_parts" / "windows"
        hits = [
            f"{path.relative_to(tree).as_posix()}:{number}"
            for path in tree.rglob("*.py")
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1)
            # The module docstring explains *why* the name is absent there;
            # prose is not an implementation.
            if "kill_alive" in line and not line.lstrip().startswith(("#", "There", "``"))
            and "kill_alive(" in line
        ]
        self.assertEqual(hits, [], "kill_alive must not be implemented under windows/")

    def test_a_foreign_probe_name_says_which_tree_owns_it(self):
        """A cross-tree name answers with a sentence, not a bare AttributeError.

        #211 moved the probes into two trees, so half of them are absent on each
        side by design. ``hasattr`` must still say False (absence is the
        contract); the *message* is what changed, so a caller reading a traceback
        learns which tree to ask instead of diffing two directories.
        """
        cases = [(linux.procs, "wmic_cmdline", "windows"),
                 (windows.procs, "kill_alive", "linux")]
        for module, name, owner in cases:
            with self.subTest(name=name):
                self.assertFalse(hasattr(module, name))
                with self.assertRaises(AttributeError) as caught:
                    getattr(module, name)
                self.assertIn(owner, str(caught.exception))
                self.assertIn(name, str(caught.exception))

    def test_an_unknown_name_still_raises_the_plain_error(self):
        """Only the *other tree's* probes get the friendly message."""
        with self.assertRaises(AttributeError) as caught:
            self.assertIsNone(linux.procs.not_a_probe)
        self.assertIn("has no attribute", str(caught.exception))
        self.assertNotIn("platform tree", str(caught.exception))

    def test_each_tree_owns_its_platform_only_probes(self):
        for name in ("openprocess_alive", "tasklist_alive", "wmic_cmdline",
                     "cim_cmdline"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(windows, name))
                self.assertFalse(hasattr(linux, name))


if __name__ == "__main__":
    unittest.main()
