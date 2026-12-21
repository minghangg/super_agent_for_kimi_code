"""P4-7-C: the decide_watch self-test is its own module, with one entry point.

The move must not change what the self-test proves. These are the counterexamples
for the *seam*, not a second copy of the A-T matrix (``test_decide_watch`` runs
that): each one fails if the extraction left a parallel implementation, lost a
check, or let the sink stop being the host's global.

Why the sink cases exist
------------------------
``DELIVERY_SINK`` cannot be passed by value: the code under test reads
``decide_watch.DELIVERY_SINK``, so a copy would leave every assertion passing
against a list nothing appends to - green while proving nothing. The accessor
pair is what keeps it a single global, and that is what these tests pin.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from super_agent import decide_watch as dw
from super_agent import decide_watch_selftest as st

ROOT = Path(__file__).resolve().parent.parent


class SinkAccessors(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, dw, "DELIVERY_SINK", dw.DELIVERY_SINK)

    def test_the_writer_sets_the_host_global_not_a_copy(self):
        before = dw.DELIVERY_SINK
        marker = []
        dw._set_sink(marker)
        self.assertIs(dw.DELIVERY_SINK, marker)
        self.assertIsNot(before, marker)

    def test_the_pair_the_entry_passes_round_trips_the_global(self):
        # A body that rebinds the sink must land on the host global, and a read
        # must see it: passing a value instead of the writer breaks both halves.
        captured = {}
        real_run = st.run

        def stub(**kwargs):
            kwargs["_set_sink"](["from-body"])
            captured["read"] = kwargs["_sink"]()
            return dw.EXIT_SELFTEST_FAILED

        dw.DELIVERY_SINK = None
        st.run = stub
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = dw.self_test()
        finally:
            st.run = real_run
        self.assertEqual(rc, dw.EXIT_SELFTEST_FAILED)
        self.assertEqual(captured["read"], ["from-body"])
        self.assertEqual(dw.DELIVERY_SINK, ["from-body"])


class OneEntryPoint(unittest.TestCase):
    def test_the_host_entry_is_a_thin_forwarder(self):
        src = inspect.getsource(dw.self_test)
        self.assertLessEqual(len(src.splitlines()), 55)
        self.assertIn("decide_watch_selftest", src)
        # No assertion body left behind: the check tags must not appear here.
        for tag in ('check("A"', 'check("V"', 'extra("C-2"'):
            self.assertNotIn(tag, src)

    def test_the_body_holds_every_check_the_matrix_reports(self):
        src = inspect.getsource(st)
        for tag in ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L",
                    "M", "N", "O", "P", "Q", "R", "S", "T", "V", "GATE", "SM"):
            self.assertIn(f'check("{tag}"', src, tag)

    def test_no_second_copy_of_the_matrix_outside_the_new_module(self):
        host = inspect.getsource(dw)
        self.assertNotIn('check("V"', host)
        self.assertNotIn("A–T＋V＋SM", host)

    def test_the_module_is_importable_on_its_own(self):
        # The body must not depend on being reached through the host's namespace.
        code = ("import super_agent.decide_watch_selftest as m;"
                "print(m.run.__name__, len(inspect.getfullargspec(m.run).kwonlyargs))")
        proc = subprocess.run(
            [sys.executable, "-c", "import inspect;" + code],
            cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        name, count = proc.stdout.split()
        self.assertEqual(name, "run")
        self.assertGreaterEqual(int(count), 30)


class BehaviourUnchanged(unittest.TestCase):
    """The public contract: the same stdout shape and the same exit code."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p47c_")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: dw.configure(dw.DecideWatchConfig()))
        root = Path(self.tmp.name)
        fx = root / "fixtures"
        for d in (root / "state", root / "ws", fx):
            d.mkdir(parents=True, exist_ok=True)
        (fx / "sessions.json").write_text(json.dumps({
            "pm-neutral_project": {"id": "session_pm_fixture"},
            "supervisor": {"id": "session_supervisor_fixture"},
            "steward": {"id": "session_steward_fixture"},
        }), encoding="utf-8")
        (fx / "issue_sessions.json").write_text("{}", encoding="utf-8")
        (fx / "ledger.jsonl").write_text("", encoding="utf-8")
        self.sends = []
        self.config = dw.DecideWatchConfig(
            state_root=root / "state", workspace_root=root / "ws",
            session_script=root / "ws" / "session_client.py",
            event_source=None, heartbeat=lambda n, e: None,
            inject_event=lambda p, b, port=0: None,
            ps_json=lambda s, timeout=60.0: (0, {}, ""),
            windowless_python=lambda: (sys.executable, ""),
            probe_session=lambda sid: (True, {"sid": sid}),
            send_transport=lambda sid, text, timeout=60.0: self.sends.append(sid),
            steer_transport=lambda sid, text: self.sends.append(sid),
            self_test_root=root / "selftest",
            fixture_sessions_path=fx / "sessions.json",
            fixture_bind_path=fx / "issue_sessions.json",
            fixture_ledger_path=fx / "ledger.jsonl")

    def test_output_shape_and_summary_line_are_unchanged(self):
        dw.configure(self.config)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            dw.self_test()
        text = buf.getvalue()
        self.assertIn("--self-test: A–T＋V＋SM", text)
        self.assertIn("[self-test] A 通过", text)
        self.assertIn("[verify] ", text)

    def test_a_failing_case_still_returns_the_selftest_exit_code(self):
        # Break one input the matrix depends on: the run must report a failure
        # with EXIT_SELFTEST_FAILED, not raise and not return 0.
        dw.configure(replace(self.config, self_test_root=None,
                             fixture_sessions_path=None))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dw.self_test()
        self.assertEqual(rc, dw.EXIT_SELFTEST_FAILED)
        self.assertIn("失败", buf.getvalue())

    def test_no_message_left_the_process(self):
        self.assertEqual(self.sends, [])


if __name__ == "__main__":
    unittest.main()
