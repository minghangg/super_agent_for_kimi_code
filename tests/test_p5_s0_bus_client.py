"""P5 S0: the shared BusClient contract, and the four silent-fallback counter-examples.

The P5 topology is one daemon for a fleet: a FleetController plus one headless
project process per project. Every process is a **client** of that daemon and
none of them hosts another. This file pins the contract the client must satisfy
and the four places where the old single-project code quietly fell back to a
local module (``wss_bus``) or a literal port:

1. ``bus_client`` speaks the daemon's real routes (``/healthz``,
   ``/events/inject``, ``/events``) - verified against a real HTTP server, not
   by reading the client's own source;
2. a threshold read that cannot reach the daemon **raises**, never returns
   ``{}`` - an empty registry silently disables every heartbeat guard;
3. ``seams.boot_id``/``seams.thresholds`` pass the injected client through, and
   ``headless`` refuses ``None`` (which used to mean "this process's own
   ``wss_bus``");
4. ``C2Leg`` in headless mode refuses ``bus=None``, while the legacy local host
   keeps working;
5. a second project's ``wss_heartbeat.bind`` cannot overwrite the first
   project's binding inside one process.

Run: ``python -m pytest tests/test_p5_s0_bus_client.py -q``
"""
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import bus_client, wss_heartbeat
from super_agent.bus_client import BusClient, BusError


class _Daemon:
    """A real HTTP server shaped like the daemon's routes, recording requests."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.health = {
            "ok": True, "ready": True, "boot_id": "boot-a", "seq": 7,
            "guardians": {
                "decide_watch": {"heartbeat": "heartbeat/decide.json",
                                 "threshold_s": 900.0, "writer": "主循环"},
                "reporter": {"heartbeat": "heartbeat/reporter.json",
                             "threshold_s": 120.0, "writer": "页面"},
                # A malformed row must be skipped, not fail the whole table.
                "broken": {"heartbeat": "", "threshold_s": 0},
            },
        }
        daemon = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:      # keep the run quiet
                return

            def _send(self, payload: dict, code: int = 200) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                daemon.calls.append({"method": "GET", "path": self.path})
                if self.path.startswith("/healthz"):
                    return self._send(daemon.health)
                if self.path.startswith("/events"):
                    return self._send({"ok": True, "events": [{"seq": 8}],
                                       "seq": 8, "next_seq": 9,
                                       "oldest_seq": 1, "boot_id": "boot-a"})
                return self._send({"ok": False}, 404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                daemon.calls.append({"method": "POST", "path": self.path,
                                     "body": body,
                                     "content_type": self.headers.get("Content-Type")})
                return self._send({"ok": True, "seq": 8})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _dead_port() -> int:
    """A port nothing listens on. Bind-then-close; only used to be refused."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestClientSpeaksTheDaemonRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self.daemon = _Daemon()
        self.addCleanup(self.daemon.stop)
        self.client = BusClient("127.0.0.1", self.daemon.port, timeout_s=2.0)

    def test_bus_get_reads_healthz(self):
        data = self.client.bus_get("/healthz")
        self.assertTrue(data["ok"])
        self.assertEqual(self.daemon.calls[-1],
                         {"method": "GET", "path": "/healthz"})

    def test_bus_post_sends_json_to_the_inject_route(self):
        self.client.bus_post("/events/inject",
                             {"event": "event.x", "payload": {"a": 1}})
        call = self.daemon.calls[-1]
        self.assertEqual((call["method"], call["path"]),
                         ("POST", "/events/inject"))
        self.assertEqual(call["content_type"], "application/json")
        self.assertEqual(call["body"],
                         {"event": "event.x", "payload": {"a": 1}})

    def test_bus_health_returns_none_instead_of_raising(self):
        down = BusClient("127.0.0.1", _dead_port(), timeout_s=0.3)
        self.assertIsNone(down.bus_health())

    def test_bus_get_raises_bus_error_when_unreachable(self):
        down = BusClient("127.0.0.1", _dead_port(), timeout_s=0.3)
        with self.assertRaises(BusError):
            down.bus_get("/healthz")

    def test_port_is_the_injected_one_and_carries_the_daemon_alias(self):
        self.assertEqual(self.client.PORT, self.daemon.port)

    def test_guardian_thresholds_rebuilds_the_tuple_table(self):
        table = self.client.guardian_thresholds()
        self.assertEqual(table["decide_watch"],
                         ("heartbeat/decide.json", 900.0, "主循环"))
        self.assertEqual(table["reporter"][1], 120.0)
        self.assertNotIn("broken", table, "形状不合的条目必须跳过")

    def test_guardian_thresholds_raises_not_empty_when_daemon_is_down(self):
        """The counter-example: ``{}`` would silently disable every guard."""
        down = BusClient("127.0.0.1", _dead_port(), timeout_s=0.3)
        with self.assertRaises(BusError):
            down.guardian_thresholds()

    def test_events_long_poll_reaches_the_events_route(self):
        data = self.client.events(since=7, wait=0.0)
        self.assertEqual(data["next_seq"], 9)
        self.assertTrue(self.daemon.calls[-1]["path"].startswith(
            "/events?since=7"))


class TestHeadlessRefusesTheLocalFallback(unittest.TestCase):
    def test_resolve_bus_refuses_none_in_headless_mode(self):
        with self.assertRaises(BusError):
            bus_client.resolve_bus(None, headless=True)

    def test_resolve_bus_returns_the_injected_client(self):
        client = BusClient("127.0.0.1", 1, timeout_s=0.1)
        self.assertIs(bus_client.resolve_bus(client, headless=True), client)

    def test_threshold_map_never_returns_an_empty_table(self):
        class Empty:
            def guardian_thresholds(self):
                return {}

        with self.assertRaises(BusError):
            bus_client.threshold_map(Empty())

    def test_boot_id_of_a_dead_shared_daemon_raises(self):
        down = BusClient("127.0.0.1", _dead_port(), timeout_s=0.3)
        with self.assertRaises(BusError):
            bus_client.boot_id_of(down)
        self.assertEqual(bus_client.boot_id_of(down, local_empty=True), "")


class _Bus:
    """The shared client as the seams see it: a port and the two readings."""

    PORT = 61111

    def __init__(self) -> None:
        self.boot_calls = 0

    def bus_health(self, port=0):
        self.boot_calls += 1
        return {"boot_id": "boot-shared", "seq": 1}

    def guardian_thresholds(self):
        return {"decide_watch": ("heartbeat/decide.json", 900.0, "主循环")}


class TestSeamsPassTheBusThrough(unittest.TestCase):
    def setUp(self) -> None:
        from super_agent.launcher_parts import seams

        self.seams = seams

    def test_boot_id_uses_the_injected_client(self):
        bus = _Bus()
        self.assertEqual(self.seams.boot_id(bus), "boot-shared")
        self.assertEqual(bus.boot_calls, 1)

    def test_thresholds_use_the_injected_client(self):
        self.assertEqual(self.seams.thresholds(_Bus())["decide_watch"][1], 900.0)

    def test_headless_thresholds_refuse_none(self):
        with self.assertRaises(BusError):
            self.seams.thresholds(None, headless=True)

    def test_headless_boot_id_refuses_none(self):
        with self.assertRaises(BusError):
            self.seams.boot_id(None, headless=True)

    def test_headless_patrol_module_refuses_none(self):
        with self.assertRaises(BusError):
            self.seams.patrol_module(None, headless=True)


class TestC2LegRefusesBusNoneWhenHeadless(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="p5s0_")
        self.addCleanup(tmp.cleanup)
        self.store = type("_Store", (), {"root": Path(tmp.name)})()

    def test_headless_without_a_bus_is_refused_at_construction(self):
        from super_agent.launcher_parts.c2 import C2Leg

        with self.assertRaises(BusError):
            C2Leg({}, self.store, bus=None, headless=True)

    def test_a_config_key_cannot_switch_headless_on(self):
        """``engine.headless`` is not a registered key: inferring it would fake
        a declaration nobody validated. The injection point is the argument."""
        from super_agent.launcher_parts.c2 import C2Leg

        leg = C2Leg({"engine": {"headless": True}}, self.store, bus=None)
        self.assertFalse(leg.headless)

    def test_the_legacy_local_host_still_builds_without_a_bus(self):
        """No ``headless`` declared ⇒ ``bus=None`` keeps its old meaning."""
        from super_agent.launcher_parts.c2 import C2Leg

        leg = C2Leg({}, self.store)
        self.assertFalse(leg.headless)
        self.assertIsNone(leg.bus)

    def test_config_refuses_headless_without_a_bus(self):
        from super_agent.launcher_parts import seams

        with self.assertRaises(BusError):
            seams.config({}, self.store, headless=True)

    def test_config_default_port_comes_from_bus_client(self):
        from super_agent.launcher_parts import seams

        _cfg, _waits, port = seams.config({}, self.store)
        self.assertEqual(port, bus_client.PORT)


class TestSecondProjectCannotOverwriteTheFirst(unittest.TestCase):
    """``wss_heartbeat.bind`` is process-global; a fleet must not share it."""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="p5hb_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # The module state is process-global by design; put it back afterwards.
        self.addCleanup(setattr, wss_heartbeat, "_OWNER", "")
        self.addCleanup(setattr, wss_heartbeat, "_THRESHOLDS", None)
        self.addCleanup(setattr, wss_heartbeat, "_STATE_ROOT", None)
        wss_heartbeat._OWNER = ""

    def _bind(self, owner: str, root: Path):
        wss_heartbeat.bind(
            thresholds=lambda: {"decide_watch": ("heartbeat/decide.json",
                                                 900.0, "主循环")},
            state_root=lambda: root, boot_id=lambda: "boot", log=lambda _m: None,
            owner=owner)

    def test_a_later_project_cannot_take_the_binding(self):
        self._bind("alpha", self.root / "alpha")
        with self.assertRaises(RuntimeError):
            self._bind("beta", self.root / "beta")
        # The refusal is not cosmetic: the first project's registry still wins.
        wss_heartbeat.write_heartbeat("decide_watch")
        self.assertTrue((self.root / "alpha" / "heartbeat" / "decide.json").is_file())
        self.assertFalse((self.root / "beta" / "heartbeat" / "decide.json").exists())

    def test_an_unnamed_rebind_cannot_take_it_either(self):
        """``wss_bus._hb_bind`` rebinds without an owner; that must be refused."""
        self._bind("alpha", self.root / "alpha")
        with self.assertRaises(RuntimeError):
            self._bind("", self.root / "other")

    def test_rebinding_the_same_owner_is_idempotent(self):
        self._bind("alpha", self.root / "alpha")
        self._bind("alpha", self.root / "alpha")
        wss_heartbeat.write_heartbeat("decide_watch")
        self.assertTrue((self.root / "alpha" / "heartbeat" / "decide.json").is_file())

    def test_an_unowned_first_bind_keeps_the_legacy_host_working(self):
        self._bind("", self.root / "legacy")
        wss_heartbeat.write_heartbeat("decide_watch")
        self.assertTrue(
            (self.root / "legacy" / "heartbeat" / "decide.json").is_file())

    def test_two_legs_for_two_projects_are_refused_at_construction(self):
        """A fleet mistake must surface where it is made, not in a swallowed beat."""
        from super_agent.launcher_parts.c2 import C2Leg

        store = type("_Store", (), {"root": self.root})()
        client = _Bus()
        first = C2Leg({}, store, bus=client, owner="alpha")
        self.assertEqual(first.owner, "alpha")
        with self.assertRaises(RuntimeError):
            C2Leg({}, store, bus=client, owner="beta")


if __name__ == "__main__":
    unittest.main()
