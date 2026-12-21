"""``/healthz`` answers from the shared projection, not from a second judge.

``super_agent.health_projection.project`` decides "alive / ready / degraded /
the one error" for every status surface. This file pins the wiring in
:func:`super_agent.launcher_parts.readapi.health_payload`: the six verdict fields
and the component rows must come from that one judge, the old public fields
(``TOP_FIELDS``/``ROUND_FIELDS``/``failures``/``ok``) must keep working, and no
counter-example may be answered by a second, disagreeing rule.

Counter-examples, one test each:

* an **optional** port conflict degrades the engine without killing it;
* a **fatal source** error outranks the optional one in ``last_error``;
* a **dead pid** and a **stale heartbeat** both read not-alive, and neither is
  reported as a component fault;
* a **normal stop** is not degraded and lists no failures;
* **no timestamp at all** is "time unknown" (``last_seen_at=null``,
  ``degraded=true``) - never a fabricated fresh instant;
* a snapshot without progress evidence is neither running nor ready;
* an unknown component field or a token never reaches the output.

Run: ``python -m pytest tests/test_readapi_projection_wiring.py -n 8 -q``
"""
from __future__ import annotations

import json
import socket
import time
import unittest
import urllib.request

from super_agent.launcher_parts import readapi

NOW = 1_800_000_000.0
CONFLICT = "OSError: [WinError 10048] port 8765 in use"


def stamp(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(NOW - seconds_ago))


def snapshot(**overrides) -> dict:
    out = {
        "pid": 4242,
        "running": True,
        "phase": "running",
        "started_at": "2027-01-15T07:00:00Z",
        "stalled": [],
        "last_loop_at": stamp(5),
        "components": {
            "engine": {"severity": "critical", "enabled": True, "kind": "thread",
                       "started": True, "running": True, "stalled": False,
                       "last_error": ""},
            "page": {"severity": "optional", "enabled": True, "kind": "service",
                     "started": True, "running": True, "stalled": False,
                     "last_error": ""},
        },
    }
    out.update(overrides)
    return out


def payload(snap: dict, **kwargs) -> dict:
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("process_state", lambda _pid: True)
    return readapi.health_payload(snap, **kwargs)


def failures(payload_: dict) -> list[tuple[str, str]]:
    return [(row["component"], row["reason"]) for row in payload_["failures"]]


class OptionalPortConflict(unittest.TestCase):
    def test_degrades_without_killing_the_engine(self):
        snap = snapshot()
        snap["components"]["page"].update(
            {"running": False, "started": True, "last_error": CONFLICT})
        out = payload(snap)
        self.assertIs(out["engine_alive"], True)
        self.assertIs(out["degraded"], True)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_error"], CONFLICT)
        self.assertEqual(failures(out), [("page", CONFLICT)])


class FatalSourceOutranks(unittest.TestCase):
    def test_the_critical_error_is_the_one_reported(self):
        snap = snapshot()
        snap["components"]["page"].update({"last_error": "port in use"})
        snap["components"]["source"] = {
            "severity": "critical", "enabled": True, "kind": "thread",
            "started": True, "running": True, "stalled": False,
            "last_error": "HTTPError: 401 Unauthorized"}
        out = payload(snap)
        self.assertEqual(out["last_error"], "HTTPError: 401 Unauthorized")
        self.assertIs(out["degraded"], True)
        self.assertEqual([name for name, _ in failures(out)], ["page", "source"])


class DeadPidAndStaleHeartbeat(unittest.TestCase):
    def test_a_dead_pid_is_not_alive(self):
        out = payload(snapshot(), process_state=lambda _pid: False)
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)
        self.assertEqual(failures(out), [], "死 pid 是引擎事实，不是组件故障")

    def test_a_stale_heartbeat_is_not_alive_but_is_not_a_fault(self):
        out = payload(snapshot(last_loop_at=stamp(78 * 60)))
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_seen_at"], stamp(78 * 60))
        self.assertIs(out["ok"], False)
        self.assertEqual(failures(out), [])


class NormalStop(unittest.TestCase):
    def test_a_clean_stop_is_not_degraded_and_has_no_failures(self):
        snap = snapshot(phase="stopped", running=False)
        snap["components"]["page"].update({"running": False})
        out = payload(snap)
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["ready"], False)
        self.assertIs(out["degraded"], False)
        self.assertEqual(out["last_error"], "")
        self.assertEqual(out["failures"], [])


class NoTimestamp(unittest.TestCase):
    def test_no_time_is_unknown_not_fresh(self):
        snap = snapshot()
        for name in ("last_loop_at", "last_round_at", "heartbeat_at", "heartbeat_ts"):
            snap.pop(name, None)
        out = payload(snap)
        self.assertIsNone(out["last_seen_at"], "缺时间不许伪造成 fresh")
        self.assertIs(out["degraded"], True)
        self.assertIs(out["engine_alive"], False)
        self.assertIs(out["running"], False)
        self.assertIs(out["ready"], False)

    def test_a_legacy_snapshot_still_reports_its_own_failures(self):
        snap = snapshot()
        for name in ("last_loop_at", "last_round_at", "heartbeat_at", "heartbeat_ts"):
            snap.pop(name, None)
        snap["components"]["page"].update({"enabled": False, "running": False,
                                           "last_error": "disabled"})
        out = payload(snap)
        self.assertIs(out["ready"], False, "无推进时间不能就绪")
        self.assertEqual(out["failures"], [], "可选腿按配置关闭不算失败")
        snap["last_loop_at"] = stamp(5)
        out = payload(snap)
        self.assertIs(out["ready"], True, "有新鲜轮次后，可选关闭不影响就绪")
        snap["components"]["source"] = {"severity": "critical", "enabled": False,
                                        "last_error": ""}
        out = payload(snap)
        self.assertIs(out["ready"], False)
        self.assertEqual(out["last_error"], "disabled")


class OldFieldsDoNotRegress(unittest.TestCase):
    def test_top_fields_round_fields_and_failures_stay(self):
        snap = snapshot()
        snap.update({"collection_complete": True, "consumption_complete": False,
                     "carry": {"owner/demo#2": 1}, "failed": ["owner/demo#1"],
                     "last_round_at": stamp(4), "round_seq": 7})
        out = payload(snap)
        for name in readapi.TOP_FIELDS + ("ok", "ready", "components", "failures",
                                          "engine_alive", "degraded", "last_error",
                                          "last_seen_at"):
            self.assertIn(name, out, name)
        self.assertEqual(out["carry"], {"owner/demo#2": 1})
        self.assertEqual(out["failed"], ["owner/demo#1"])
        self.assertEqual(out["last_round_at"], stamp(4))
        self.assertEqual(out["round_seq"], 7)
        self.assertFalse(out["consumption_complete"])

    def test_round_fields_stay_absent_before_the_first_round(self):
        out = payload(snapshot())
        from super_agent.engine_parts.round import ROUND_FIELDS

        for name in ROUND_FIELDS:
            self.assertNotIn(name, out, name)


class ComponentWhitelist(unittest.TestCase):
    def test_unknown_fields_and_tokens_never_reach_the_output(self):
        snap = snapshot()
        snap["components"]["engine"].update(
            {"token": "ghp_should_never_show", "config": {"secret": "x"}})
        snap["internal_secret_table"] = {"token": "ghp_should_never_show"}
        out = payload(snap)
        self.assertNotIn("token", out["components"]["engine"])
        self.assertNotIn("config", out["components"]["engine"])
        self.assertNotIn("internal_secret_table", out)
        self.assertEqual(set(out["components"]["engine"]),
                         set(readapi.COMPONENT_FIELDS))
        self.assertNotIn("ghp_should_never_show",
                         json.dumps(out, ensure_ascii=False))

    def test_the_component_whitelist_is_the_projection_whitelist(self):
        from super_agent import health_projection

        self.assertEqual(readapi.COMPONENT_FIELDS,
                         health_projection.COMPONENT_FIELDS)
        self.assertEqual(readapi.OPTIONAL_COMPONENT_FIELDS,
                         health_projection.OPTIONAL_COMPONENT_FIELDS)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class OverHttp(unittest.TestCase):
    """The verdict fields are on the wire, not only in the dict."""

    def fetch(self, snap: dict) -> dict:
        port = free_port()
        server, thread = readapi.serve(host="127.0.0.1", port=port,
                                       snapshot=lambda: snap)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz",
                                        timeout=5) as response:
                return json.loads(response.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_an_optional_conflict_is_readable_over_http(self):
        snap = snapshot()
        snap["components"]["page"].update({"running": False,
                                           "last_error": CONFLICT})
        snap["last_loop_at"] = stamp(0)
        out = self.fetch(snap)
        self.assertIs(out["degraded"], True)
        self.assertEqual(out["last_error"], CONFLICT)
        self.assertIn("last_seen_at", out)

    def test_a_snapshot_without_time_never_claims_fresh(self):
        snap = snapshot()
        for name in ("last_loop_at", "last_round_at", "heartbeat_at", "heartbeat_ts"):
            snap.pop(name, None)
        out = self.fetch(snap)
        self.assertIsNone(out["last_seen_at"])
        self.assertIs(out["degraded"], True)


if __name__ == "__main__":
    unittest.main()
