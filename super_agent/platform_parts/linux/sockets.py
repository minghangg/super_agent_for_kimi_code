"""POSIX loopback bind policy: turn ``SO_REUSEADDR`` on.

On POSIX the flag does **not** permit a second listener to take a live port - the
kernel still refuses that - and it is what allows rebinding a port whose previous
connections are still in ``TIME_WAIT``. Measured 2026-12-06 on the Linux dev box:
after a clean ``shutdown()`` + ``server_close()`` the port answered
``EADDRINUSE (98)`` for three attempts, so "stop then start again" failed there
while passing on Windows.

A socket that is already bound or closed cannot take options. That is not a
fault here: the following bind reports the real problem, and this helper exists
only to make the *restart* work.
"""
from __future__ import annotations

import socket


def apply_loopback_reuse(server) -> None:
    """Set ``SO_REUSEADDR`` for ``server`` so the restart can skip ``TIME_WAIT``.

    Call from ``server_bind`` before the base implementation binds.
    """
    try:
        server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    except OSError:
        return


__all__ = ["apply_loopback_reuse"]
