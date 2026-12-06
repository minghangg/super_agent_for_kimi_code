"""Pin the suite to "no private file", so a run does not depend on the laptop.

``agent_config`` reads ``new_workbench/config/agent.json`` when
``$SAFKC_AGENT_CONFIG`` is unset, and that file is private, untracked and absent
from a clone. A checkout that happens to carry one then runs a *different*
suite: measured 11 failed live against 2 failed in a clean clone (P1-1, #98
fix 1), which makes every red ambiguous between "the code is wrong" and "this
machine is configured".

Pointing the variable at a path that cannot exist makes the two runs one shape:
every test starts from the public defaults, and a test that wants a private
file sets its own variable (``tests/test_agent_config.py`` does, per test).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ``<checkout>/tests/no-such-agent.json``: inside the checkout only so the
# name is self-explanatory in a traceback; it is never created.
os.environ["SAFKC_AGENT_CONFIG"] = str(ROOT / "tests" / "no-such-agent.json")

# One spelling of the temp root for the whole run (#209 A). ``tempfile`` answers
# whatever the environment says, and a Windows CI runner says the 8.3 **short**
# form while every subject under test resolves to the long one. Both name one
# directory, so 28 case assertions compared two spellings of one path and
# reported inequality (CI run 47607329377). Pinning the process temp root once
# is the single source those cases share, because the alternative (editing 14
# files' assertions) leaves the next file free to spell it wrong again.
_tmp = os.environ.get("TEMP") or os.environ.get("TMP") or ""
if _tmp:
    os.environ["TEMP"] = os.environ["TMP"] = os.path.realpath(_tmp)
import tempfile as _tempfile  # noqa: E402  (after the pin above, which it reads)

_tempfile.tempdir = os.path.realpath(_tempfile.gettempdir())

# One full run per machine, and not from a worker. The rule already existed in
# the charters; nothing executed it, so a worker ran the full suite while a
# scout was running the same suite and five pytest processes deadlocked on the
# same temp dirs (2026-11-25). The hook is a no-op when no session key is set,
# which keeps plain checkouts, CI and human shells working unchanged.
if (os.environ.get("SAFKC_SKIP_FULL_SUITE_GUARD") or "").strip() not in ("1", "true", "yes"):
    from super_agent import full_suite_guard as _guard

    _hooks = _guard.install_pytest_hook()
    if _hooks:
        pytest_configure, pytest_unconfigure = _hooks
