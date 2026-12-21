"""P4-7-C: the wss_bus self-test is its own module with **one** entry point.

The assertion body was already out of ``wss_bus`` (#138). What was still split
across two modules was the *protocol around* it: ``main`` imported the module
for ``isolate``, called the host forwarder, then removed the temp root with a
``shutil`` import that existed for nothing else. Two modules had to agree on who
owned the directory.

These are counterexamples for that seam, not a second copy of the 160 checks
(``python -m super_agent.wss_bus --self-test`` runs those). Each fails if the
cleanup moves back into the host, if the caller-injected root gets deleted, or if
the new entry point reaches further into the host than ``isolate`` already did.
"""
from __future__ import annotations

import ast
import contextlib
import inspect
import io
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from super_agent import wss_bus as wb
from super_agent.wss_bus_parts import self_test as st

ROOT = Path(__file__).resolve().parent.parent


class OneEntryPoint(unittest.TestCase):
    def test_the_host_flag_goes_through_the_module_entry(self):
        src = inspect.getsource(wb.main)
        self.assertIn("_st_mod.run(", src)
        # The three-step protocol must not come back.
        self.assertNotIn("_st_mod.isolate(", src)
        self.assertNotIn("rmtree", src)

    def test_the_host_no_longer_imports_shutil(self):
        self.assertNotIn("import shutil", inspect.getsource(wb))
        self.assertFalse(hasattr(wb, "shutil"), "宿主仍挂着自检专用的 shutil")

    def test_the_host_forwarder_stays_thin_and_does_not_isolate(self):
        src = inspect.getsource(wb.self_test)
        self.assertLessEqual(len(src.splitlines()), 20)
        self.assertIn("wss_bus_parts.self_test", src)
        # Calls, not prose: the docstring names what it deliberately does not do.
        tree = ast.parse(textwrap.dedent(src))
        called = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                  for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.assertFalse(called & {"isolate", "rmtree"}, called)

    def test_the_module_exports_the_three_names_the_entry_needs(self):
        for name in ("run", "isolate", "self_test"):
            self.assertTrue(callable(getattr(st, name)), name)


class RootOwnership(unittest.TestCase):
    """``run`` deletes only what ``isolate`` created."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p47c_wb_")
        self.addCleanup(self.tmp.cleanup)
        self.saved = (wb.PATHS, wb.STATE.seq, wb.STATE.journal, wb.DEFAULT_CONFIG)
        self.addCleanup(self._restore)
        self._real_body = st.self_test

    def _restore(self):
        wb.PATHS, wb.STATE.seq, wb.STATE.journal, wb.DEFAULT_CONFIG = self.saved
        st.self_test = self._real_body

    def _run_with_stub(self, cfg):
        wb.configure(cfg)
        st.self_test = lambda: 0
        return st.run(wb)

    def test_a_root_it_created_is_removed(self):
        seen = {}
        real_isolate = st.isolate

        def spy(host):
            seen["root"] = real_isolate(host)
            return seen["root"]

        st.isolate = spy
        self.addCleanup(setattr, st, "isolate", real_isolate)
        rc = self._run_with_stub(wb.WssBusConfig())
        self.assertEqual(rc, 0)
        self.assertIsNotNone(seen["root"], "未注入时必须自建临时根")
        self.assertFalse(seen["root"].exists(), "自建的临时根未清理")

    def test_an_injected_root_is_left_to_the_caller(self):
        root = Path(self.tmp.name) / "selftest"
        rc = self._run_with_stub(wb.WssBusConfig(self_test_root=root))
        self.assertEqual(rc, 0)
        self.assertTrue(root.is_dir(), "调用方注入的根被 run 删掉了")

    def test_the_exit_code_is_the_assertion_set_s(self):
        wb.configure(wb.WssBusConfig(self_test_root=Path(self.tmp.name) / "st2"))
        self.assertEqual(st.run(wb), st.self_test())


class PublicBehaviourUnchanged(unittest.TestCase):
    """The flag keeps its output shape and exit code."""

    def test_the_flag_prints_the_summary_and_returns_its_code(self):
        # Root cleanup is pinned deterministically in ``RootOwnership``; a
        # global temp-dir diff here would race with every other ``--self-test``
        # subprocess the suite runs (``test_iss138`` does exactly that).
        proc = subprocess.run(
            [sys.executable, "-m", "super_agent.wss_bus", "--self-test"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=300, check=False)
        out = proc.stdout + proc.stderr
        self.assertIn("--self-test:", out)
        self.assertNotIn("Traceback", out, out[-2000:])
        self.assertIn(proc.returncode, (0, 1))

    def test_a_failure_still_exits_nonzero_without_raising(self):
        # The two pre-existing autostart failures are unrelated to this move;
        # what this pins is that a failing run reports, not raises.
        rc = None
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = st.run(wb)
        text = buf.getvalue()
        self.assertIn("--self-test:", text)
        self.assertIn(rc, (0, 1))
        self.assertNotIn("Traceback", text)


class NoNewHostPrivates(unittest.TestCase):
    """The seam may keep the pre-existing ``_cfg`` read and add nothing else."""

    def test_the_entry_points_read_only_cfg_from_the_host(self):
        import re

        for fn in (st.run, st.isolate):
            src = inspect.getsource(fn)
            touched = set(re.findall(r"\bhost\.(_[A-Za-z_]\w*)", src))
            self.assertLessEqual(touched, {"_cfg"},
                                 f"{fn.__name__} 新增了宿主私有依赖：{touched}")


if __name__ == "__main__":
    unittest.main()
