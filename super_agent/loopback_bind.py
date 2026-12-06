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

The two facts being balanced, because they point opposite ways:

* **Windows**: ``SO_REUSEADDR`` lets a second process bind a port that is
  *listening*. Two services both exit 0, the second answers nothing, and every
  link the first handed out breaks. Off is correct.
* **POSIX**: ``SO_REUSEADDR`` does **not** permit that -- a live listener is
  still refused -- and it is what allows rebinding after ``TIME_WAIT``. On is
  correct, and off is the defect.

So the policy is "off on Windows, on elsewhere". The platform question is asked
of :mod:`super_agent.platform_parts.detect`, not by spelling ``os.name`` again:
``tests/test_platform_parts.py`` refuses a second platform opinion anywhere in
the package, and a bind policy is not the place to start one.
"""
from __future__ import annotations

import socket

from .platform_parts import detect


def apply_loopback_reuse(server) -> None:
    """Set ``SO_REUSEADDR`` for ``server`` where it means "skip TIME_WAIT".

    Call from ``server_bind`` before the base implementation binds. On Windows
    this is a no-op, so the takeover refusal stays exactly as it was.
    """
    if detect.is_windows():
        return
    try:
        server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    except OSError:
        # A socket already bound or closed cannot take options. That is not a
        # fault here: the following bind reports the real problem, and this
        # helper exists only to make the *restart* work.
        return
