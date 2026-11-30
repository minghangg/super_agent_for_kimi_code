"""The two size-baseline tables, kept out of :mod:`module_size` (user 2026-11-30).

Why a data module
-----------------
``BASELINE`` and ``CODE_BASELINE`` are **data**, not logic: every entry is a number
a change must lower rather than raise. Two reasons they live here instead of in
``tools/module_size.py``:

* ``module_size.py`` is already over the 300 logic-line target it enforces, and
  ``worker.md`` §3.1 forbids letting an over-limit file grow. Adding a table is
  adding dozens of lines; moving the table out is the split that rule asks for.
* They are edited by hand on every change that lowers debt, and a reader looking
  for "what is the recorded size of X" should not have to scroll a parser.

The keys are **paths below ``super_agent/``**, not bare filenames (#164): seven
``__init__.py`` and two ``components.py`` share a name, so a filename key would
attach one file's baseline to another without raising.

Historical-debt position
------------------------
A file that was already over the line when it was first measured is **never a
failure for being big** (user 2026-11-25). Blocking those stops work on exactly
the code that needs work, and the first thing a blocked person does is route
around the rule. ``worker.md`` §3.1.1 says the same from the other side:
refusing to edit a large file is a P0, because it makes the debt permanent.
"""
from __future__ import annotations

from pathlib import Path

#: Physical lines, measured when the file first came under measurement.
#:
#: ``#164`` closed the scan's blind spot: until then only top-level modules under
#: ``super_agent/`` were measured, so every subpackage module was invisible no
#: matter how large it got. The entries below the marker are recorded at the size
#: they had the day the blind spot closed.
BASELINE = {
    "engine.py": 5787,
    "wss_bus.py": 4289,
    "decide_watch.py": 4237,
    "dispatch_cli.py": 1537,
    "console.py": 1436,
    "cli.py": 1385,
    "reporter.py": 1350,
    "markers.py": 1324,
    "issue_cli.py": 1284,
    "direct.py": 1141,
    "autostart.py": 933,
    "assignments.py": 932,
    "store.py": 821,
    # ---- first measured in #164, when the scan became recursive -----------
    "decide_watch_parts/liveness.py": 790,
    "monitor.py": 624,
    "wss_bus_parts/self_test.py": 611,
    "ctx_gate.py": 603,
    "brief.py": 578,
    "requirements.py": 549,
    "session_alarm.py": 539,
    "session_events.py": 506,
    "allowlist.py": 448,
    "at_serve.py": 442,
    "dev_quota.py": 421,
    "envelope.py": 412,
    "bus.py": 398,
    "requirement_cli.py": 376,
}

#: Code lines (no blanks, no ``#``-only lines) at the moment that metric started
#: (user 2026-11-28). Physical size alone rewarded two things that are not "a
#: smaller file": deleting logic and writing prose in its place (number flat,
#: content gone), and compressing twenty explanatory lines into one unreadable
#: line (number down, readability worse). Both are invisible to ``wc -l``.
#:
#: **Both columns must not grow.** Comments stay free to write: this repository's
#: comments explain *why*, and deleting them to hit a number is the loss the rule
#: exists to prevent. These are current values, not historical peaks.
CODE_BASELINE = {
    "engine.py": 3485,
    "wss_bus.py": 2526,
    "decide_watch.py": 2638,
    "dispatch_cli.py": 1214,
    "console.py": 1170,
    "cli.py": 896,
    "reporter.py": 1011,
    "markers.py": 870,
    "issue_cli.py": 1065,
    "direct.py": 908,
    "autostart.py": 752,
    "assignments.py": 777,
    "store.py": 675,
    # ---- first measured in #164, when the scan became recursive -----------
    "decide_watch_parts/liveness.py": 623,
    "monitor.py": 521,
    "wss_bus_parts/self_test.py": 592,
    "ctx_gate.py": 488,
    "brief.py": 488,
    "requirements.py": 471,
    "session_alarm.py": 434,
    "session_events.py": 401,
    "allowlist.py": 376,
    "at_serve.py": 366,
    "dev_quota.py": 364,
    "envelope.py": 323,
    "requirement_cli.py": 322,
    "bus.py": 311,
}


def relative_name(path: Path, root: Path) -> str:
    """``path`` as a forward-slash string below ``root``; the full path otherwise.

    The key every baseline table is indexed by (#164). A bare filename collides
    once the scan is recursive -- seven ``__init__.py`` and two
    ``components.py`` already share a name -- and a colliding key does not
    raise: it silently attaches one file's baseline to another.

    Lives here rather than in :mod:`module_size` because that file is over the
    target it enforces, and a new pure helper is exactly what ``worker.md``
    §3.1 says must not be added to an over-limit file.
    """
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()
