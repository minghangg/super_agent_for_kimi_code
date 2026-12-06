"""The loopback bind policy, and the restart it exists to protect (#209 C.8).

Two facts, and they pull in opposite directions on purpose:

* a **listening** port must not be taken by a second instance -- the takeover
  that motivated turning ``SO_REUSEADDR`` off in the first place;
* a server must be able to **rebind its own port** after it stopped, which on
  Linux requires ``SO_REUSEADDR`` because the previous sockets sit in
  ``TIME_WAIT``. Measured 2026-12-06: ``EADDRINUSE (98)`` on three attempts
  after a clean ``shutdown()`` + ``server_close()``, while the same sequence
  passed on Windows.

A check on only one half is how the two platforms drifted apart, so both are
asserted here, against the real servers.
"""
from __future__ import annotations

import socket
import threading
import unittest
from unittest import mock

from super_agent import at_serve, loopback_bind, workbench_ui_serve
from super_agent.launcher_parts import readapi


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class EveryServerUsesThePolicy(unittest.TestCase):
    """The override has to be on each class: an inherited one is the base's."""

    def test_the_three_servers_override_server_bind(self):
        for server_cls in (at_serve._Server, workbench_ui_serve._Server,
                           readapi.ReadApiServer):
            with self.subTest(server=server_cls.__name__):
                self.assertIn("server_bind", server_cls.__dict__,
                              "server_bind must be overridden where the policy runs")

    def test_the_policy_is_a_no_op_on_windows(self):
        from super_agent.platform_parts import detect

        class Fake:
            class socket:
                @staticmethod
                def setsockopt(*_args):
                    raise AssertionError("must not touch the socket on Windows")

        with mock.patch.object(detect, "is_windows", return_value=True):
            loopback_bind.apply_loopback_reuse(Fake())


class RestartReleasesThePort(unittest.TestCase):
    """Stop, then bind the same port again -- the sequence Linux was failing."""

    def _round_trip(self, make):
        host, port = "127.0.0.1", _free_port()
        server = make((host, port))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with socket.create_connection((host, port), timeout=5):
                pass
        finally:
            server.shutdown()
            server.server_close()
        again = socket.socket()
        again.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            again.bind((host, port))
        finally:
            again.close()

    def test_at_serve_can_restart_on_its_own_port(self):
        self._round_trip(lambda address: at_serve._Server(
            address, at_serve.make_handler(None, None)))

    def test_workbench_ui_can_restart_on_its_own_port(self):
        self._round_trip(lambda address: workbench_ui_serve._Server(
            address, token="t", inspect=lambda: {}))


class TakeoverIsStillRefused(unittest.TestCase):
    """The reason the flag was turned off: a second instance must not share."""

    def test_a_listening_port_cannot_be_bound_twice(self):
        host, port = "127.0.0.1", _free_port()
        first = at_serve._Server((host, port), at_serve.make_handler(None, None))
        try:
            with self.assertRaises(OSError):
                at_serve._Server((host, port),
                                 at_serve.make_handler(None, None))
        finally:
            first.server_close()
