"""One loopback bind policy for every service this package starts (#209 C.8).

Why a module: three servers -- ``at_serve._Server``, ``workbench_ui_serve._Server``
and ``launcher_parts.readapi.ReadApiServer`` -- each turned ``SO_REUSEADDR`` off
to stop a second instance from silently taking a listening port. That reason is
Windows-specific, and the same flag also removes the option Linux needs to
rebind a port whose previous connections are still in ``TIME_WAIT``. Measured
2026-12-06 on the Linux dev box: after a clean ``shutdown()`` +
``server_close()`` the port answered ``EADDRINUSE (98)`` for three attempts, so
"stop then start again" failed there while passing on Windows. Three copies of
that judgement is how one of them drifts, so the rule lives here once.

#211 moved the two platform answers into the platform packages:
:mod:`super_agent.platform_parts.linux.sockets` turns the flag on and
:mod:`super_agent.platform_parts.windows.sockets` is a deliberate no-op. What
stays here is the single call site the three servers share, so the servers keep
importing one name and never learn which platform they are on.

The platform question is asked of :mod:`super_agent.platform_parts.detect`, not
by spelling ``os.name`` again: ``tests/test_platform_parts.py`` refuses a second
platform opinion anywhere in the package, and a bind policy is not the place to
start one.
"""
from __future__ import annotations

from .platform_parts import apply_loopback_reuse

__all__ = ["apply_loopback_reuse"]
