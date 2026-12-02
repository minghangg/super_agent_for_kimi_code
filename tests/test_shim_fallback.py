"""The ``decide_watch`` shim's fallback rules, in their own file.

Split out of ``test_decide_watch.py`` for the line-count gate (ISS-136 QA cid
7185385331): that file sat at 488 before this ticket's fix and 492 after, which is
not the ≥5% net reduction ``worker.md`` §3.1.1 asks of a change to an over-300-line
file. Moving this class out takes the parent below its 464-line ceiling without
touching what any test does.

Two rules live here, and both are about **not swallowing** a broken import:

* an inner dependency missing must raise out of the loader, not degrade silently;
* the whole package missing is the only case that falls back to the legacy copy.

Both run the real import in a subprocess, because the point is what the
interpreter does at import time. The blocker uses ``find_spec`` (PEP 451) - see
:mod:`support_import_blocker` for why the legacy ``find_module`` protocol made
this test green on 3.10 and red on 3.13.

Run: ``python -m pytest tests/test_shim_fallback.py -q``
"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

import workbench_support
from support_import_blocker import blocker_source
from test_decide_watch import Fixture

ROOT = Path(__file__).resolve().parent.parent


class ShimFallback(Fixture):
    def test_inner_dependency_missing_must_raise_out_of_loader(self):
        code = (
            "import sys, importlib\n"
            + blocker_source(
                "fullname.startswith('super_agent') and fullname != 'super_agent'",
                message="inner missing")
            + "try:\n"
            "    importlib.import_module('super_agent.decide_watch')\n"
            "except ModuleNotFoundError as e:\n"
            "    print('RAISED', e.name)\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(3)\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RAISED super_agent.", proc.stdout)

    def test_whole_package_missing_falls_back_to_legacy_exports(self):
        """The shim's fallback, run against where the shim actually lives now.

        Two facts, checked separately because the first was once used to argue
        the second and they are not the same:

        * the **files** are alive -- ``legal/tools/decide_watch.py`` and its
          ``_legacy`` copy exist and import, which is what this case runs;
        * the **launch path** is not -- ``$root/tools/`` does not exist any
          more, so ``start_bus_watch.ps1:39`` and
          ``decide_watch_iss25_7.json``'s ``startup_script`` both point at a
          dead directory (QA cid 7336266887 P2-2).

        So the shim must not be deleted for "the premise is gone": the code is
        live, and the rule it encodes (a missing ``super_agent`` falls back,
        an inner import error does not) is still the rule a repair would have
        to obey. Whether the rollback script gets repointed is the workbench
        repository's decision, not this case's. ``workbench_support.tool`` is
        the one place that knows the current locations.
        """
        shim = workbench_support.tool("decide_watch")
        if shim is None:
            self.skipTest("the decide_watch shim is not in this checkout")
        legacy = shim.parent / "decide_watch_legacy.py"
        if not legacy.is_file():
            self.skipTest("the shim has no legacy copy beside it")
        lwa_tools = shim.parent
        code = (
            "import sys\n"
            + blocker_source(
                "fullname == 'super_agent' or fullname.startswith('super_agent.')",
                name="'super_agent'", message="package missing")
            + "sys.path.insert(0, %r)\n"
            "import decide_watch\n"
            "print('LEGACY', decide_watch.LEGACY_FALLBACK_PATH)\n"
            "print('HASH', decide_watch.LEGACY_FALLBACK_HASH[:12])\n"
            "print('SELFTEST', hasattr(decide_watch, 'self_test'))\n"
        ) % str(lwa_tools)
        proc = subprocess.run([sys.executable, "-c", code],
                              cwd=str(lwa_tools.parent),
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("decide_watch_legacy.py", proc.stdout)
        self.assertIn("HASH ", proc.stdout)
        self.assertIn("SELFTEST True", proc.stdout)


if __name__ == "__main__":
    unittest.main()
