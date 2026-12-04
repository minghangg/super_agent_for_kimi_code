"""#204 r2: the CLI defaults -- an implicit request must not report a problem.

Why this is its own file: the P2 in the QA rejection was not a backend bug but an
**argparse default** bug -- a hard-coded ``startup`` default made every normal
install on POSIX print "该后端只在 Windows 可用" before falling back. The rule is
narrow enough to pin here: ``""`` means "the caller expressed no preference".
"""
from __future__ import annotations

import unittest
from pathlib import Path

from super_agent import autostart, autostart_backend
from super_agent.autostart_backend import Host


class ImplicitChoiceTests(unittest.TestCase):
    def posix(self) -> Host:
        return Host(on_windows=False, has_systemd=True)

    def windows(self) -> Host:
        return Host(on_windows=True, has_systemd=False)

    def test_empty_request_returns_no_problem_on_posix(self) -> None:
        backend, problem = autostart_backend.resolve("", host=self.posix())
        self.assertEqual(problem, "")
        self.assertEqual(backend, "systemd")

    def test_empty_request_returns_no_problem_on_windows(self) -> None:
        backend, problem = autostart_backend.resolve("", host=self.windows())
        self.assertEqual(problem, "")
        self.assertEqual(backend, "startup")

    def test_whitespace_only_is_also_implicit(self) -> None:
        self.assertEqual(autostart_backend.resolve("   ", host=self.posix()),
                         ("systemd", ""))

    def test_explicit_windows_backend_on_posix_still_reports(self) -> None:
        backend, problem = autostart_backend.resolve("startup", host=self.posix())
        self.assertEqual(backend, "")
        self.assertIn("只在 Windows", problem)

    def test_source_defaults_are_empty(self) -> None:
        """Both dispatchers must spell ``default=""``: a hard-coded ``startup`` was the bug.

        Checked on the source because neither module exposes a parser builder --
        an AST-free ``hasattr`` guard would silently pass when the builder is
        absent, which is how a "test" that proves nothing gets written.
        """
        root = Path(__file__).resolve().parent.parent / "super_agent"
        for name in ("decide_watch.py", "monitor.py"):
            self.assertRegex((root / name).read_text(encoding="utf-8"),
                             r'add_argument\("--backend", default=""')

    def test_backends_tuple_is_the_one_everyone_reads(self) -> None:
        self.assertIs(autostart.BACKENDS, autostart_backend.BACKENDS)


if __name__ == "__main__":
    unittest.main()
