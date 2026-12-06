"""Super-agent engine skeleton (M0: read-only, observe-first).

Every module in this package is deterministic and holds no credentials.
External side effects are centralised behind ``Engine.dispatch_enabled`` and
counted, so the default observe mode can be verified to perform zero of them.

The import also pins this process's console to UTF-8 (#209 B), inline and with no
package import of its own. Every CLI and self-test here is reached through
``python -m super_agent.<module>``, which imports this file first, so one call
covers them all: on a ``cp1252`` console the first Chinese diagnostic otherwise
raises ``UnicodeEncodeError`` (measured 2026-12-06, 22 of 78 CI failures).

Why inline and not a helper module: ``tests/test_shim_fallback.py`` installs a
meta-path finder that refuses **every** ``super_agent.*`` import except the
package itself, to prove a broken inner dependency raises out of the loader. An
``from . import ...`` here would meet that finder during package init and fail
for a reason the test is not about. ``reconfigure`` on the two stdio objects is
three lines, so the extra module bought nothing and cost that test.
"""
import sys as _sys

#: UTF-8 is what every consumer of this package reads: the workbench page, the
#: issue channel and the suite. ``backslashreplace`` is the last resort so a
#: console with an older codepage gets an escape rather than a traceback -- a
#: legacy terminal is not an engine fault, and failing loud is for those.
#
#: The pytest exemption is **per stream, not per process** (#209 r3). It used to
#: be `"pytest" not in sys.modules`, which was right for pytest's own capture
#: objects -- reconfiguring those changes how captured text is re-encoded -- but
#: wrong for everything else: a test that calls this package in-process (the
#: `ctx_gate` CLI cases do) still wrote to a `cp1252` stream and raised
#: `UnicodeEncodeError` on the first Chinese diagnostic. Twelve of the r3 CI
#: failures were that. pytest's captures are `EncodedFile`-like objects without
#: `reconfigure`; a real `TextIOWrapper` keeps it even under `-s`.
for _stream in (_sys.stdout, _sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure is not None:
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):
            # A closed or detached stream has no reader to disappoint.
            pass

__version__ = "0.1.0"
