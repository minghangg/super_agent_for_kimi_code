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
import threading
from pathlib import Path

import pytest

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
import tempfile as _tempfile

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

# ---------------------------------------------------------------------------
# ``os.chdir`` is process-wide state, and xdist gives each worker *threads*
# that run tests concurrently. Two files that each chdir into their own scratch
# directory then steal each other's cwd: the failure looks like a product bug
# ("(cwd/'data').is_dir()" false while a sibling had already moved cwd) and it
# never reproduces when the file runs alone.
#
# A lock, not a rewrite: nine files chdir because their subject *is* "which root
# does the CLI pick from this directory", so passing a root explicitly would
# stop testing what they test. Only tests marked ``chdir`` take the lock, so the
# rest of the suite keeps its parallelism.
_CWD_LOCK = threading.Lock()


def pytest_configure(config):  # noqa: D103  pytest hook
    config.addinivalue_line(
        "markers",
        "chdir: this test changes the process working directory; run it "
        "exclusively")


@pytest.fixture(autouse=True)
def _restore_environment():
    """Put the process environment back after every test.

    Several files set ``os.environ[...]`` directly and restore the value they
    captured when they started. Under xdist the tests share one process, so
    "the value I captured" may already be another test's: the restore then
    writes a stale root into every later test, and a suite that is green alone
    goes red in a crowd (measured: 147 failures on the 2-core host, all in files
    that pass one at a time). Snapshotting here — before the test, for the whole
    process — makes the restore exact regardless of what the test did.
    """
    before = dict(os.environ)
    yield
    now = dict(os.environ)
    for key in now.keys() - before.keys():
        os.environ.pop(key, None)
    for key, value in before.items():
        if now.get(key) != value:
            os.environ[key] = value


_WSS_PRISTINE = None
_DW_PRISTINE = None


@pytest.fixture(autouse=True)
def _reset_module_singletons():
    """Restore the module-level config objects a test may have replaced.

    ``wss_bus.DEFAULT_CONFIG`` is a module global that ``configure()`` replaces;
    one test that installs a fake boundary then leaks into the next, and a case
    asserting "nothing is injected" sees the previous test's injections. Same
    shape as ``agent_config``'s cache, which is reset beside it.

    Only the *pristine* object is restored: the point is that every test starts
    from the shipped defaults, not that a test may not configure anything.
    """
    global _WSS_PRISTINE, _DW_PRISTINE
    from super_agent import agent_config, decide_watch, wss_bus

    if _WSS_PRISTINE is None:
        _WSS_PRISTINE = wss_bus.DEFAULT_CONFIG
        _DW_PRISTINE = decide_watch.DEFAULT_CONFIG
    decide_watch.DEFAULT_CONFIG = _DW_PRISTINE
    wss_bus.DEFAULT_CONFIG = _WSS_PRISTINE
    wss_bus.PATHS = wss_bus.Paths(_WSS_PRISTINE.state_root or Path("."))
    # ``PORT`` is a third module global ``configure()`` writes. Left behind, a
    # test that bound a fake port makes ``seams.config`` answer that port while
    # the documented default still says 58800 (measured: 59999 vs 58800).
    wss_bus.PORT = 0
    agent_config._reset_cache()
    agent_config.set_root_override(None)
    # ``probes._CODE_VERSION`` is a fourth: it caches (commit, dirty) for the
    # life of the process, on the theory that ``git status`` is expensive and
    # every round asks. A test that ran with a patched ``subprocess.run`` or from
    # a different cwd left its answer behind, and a later test's doctor compared
    # the previous commit against this checkout's HEAD and reported
    # "stale code: running=<old> HEAD=<now>" - a failure that only exists in a
    # crowd (measured: test_doctor_is_all_green_when_healthy, green alone).
    from super_agent.engine_parts import probes
    probes._CODE_VERSION = None
    yield


@pytest.fixture(autouse=True)
def _reset_process_singletons():
    """Clear process-wide bindings a test may have claimed.

    ``wss_heartbeat`` refuses a second owner in one process *on purpose*: one
    process serves one project. pytest-xdist runs many tests in one process, so
    the refusal would fire on the previous test's claim rather than on the
    mistake it exists to catch. Reset before every test, not after: a test that
    fails mid-way still leaves a clean process for the next one.
    """
    from super_agent import wss_heartbeat

    reset = getattr(wss_heartbeat, "reset_for_tests", None)
    if callable(reset):
        reset()
    yield


@pytest.fixture(autouse=True)
def _serialise_chdir_tests(request):
    """Hold the process-wide cwd lock for every test marked ``chdir``."""
    if request.node.get_closest_marker("chdir") is None:
        yield
        return
    with _CWD_LOCK:
        yield
