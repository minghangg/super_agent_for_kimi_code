"""Fixtures for the #158 tests: a state root and a *real* lock holder.

The holder is deliberately not a mock. It writes ``\\0``, locks offset 0 through
``a+b``, then truncates and writes the record over that byte - byte for byte what
``decide_watch.acquire_lock`` does. Only that shape reproduces the measured
``PermissionError`` on a whole-file read, so only it can prove the probe reads
around the locked byte instead of tripping over it.

Keeping this beside the tests (rather than inside them) is the repository's
convention for shared test rigs - ``test_iss162_project_models`` and
``test_iss165_envelope_state`` already read their fixtures from a ``*_support``
module, which keeps each test file under the line target.

Run: ``python -m pytest tests/test_iss158_c2_mutex.py -q``
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path

from super_agent.launcher_parts import c2


class Bus:
    """The bus seam the leg posts through; every call is recorded, never sent."""

    PORT = 58800

    def __init__(self) -> None:
        self.posts: list[tuple] = []

    def bus_get(self, path, timeout=0, port=0):
        return {"events": [], "next_seq": 1, "seq": 1, "oldest_seq": 1,
                "boot_id": "b1"}

    def bus_health(self, port=0):
        return {"boot_id": "b1", "seq": 1}

    def bus_post(self, path, body, port=0):
        self.posts.append((path, body))
        return {"ok": True}

    def guardian_thresholds(self):
        return {"decide_watch": ("heartbeat/decide.json", 900.0, "主循环"),
                "delivery_watch": ("heartbeat/delivery.json", 900.0, "收单哨"),
                "supervisor_notice": ("heartbeat/supervisor_notice.json",
                                      900.0, "投递哨")}


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root


class Fixture(unittest.TestCase):
    """A state root, a fake bus, and helpers to take / leave the real lock."""

    def setUp(self) -> None:
        from super_agent import decide_watch as dw

        tmp = tempfile.TemporaryDirectory(prefix="iss158_")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lambda: dw.configure(dw.DecideWatchConfig()))
        self.root = Path(tmp.name)
        self.state = self.root / "data"
        self.state.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.state / "decide_watch.lock"
        self.bus = Bus()
        self.store = Store(self.state)
        self.holders: list = []

    # ---------------------------------------------------------------- holders
    def hold(self, record: dict | bytes | None = None) -> Path:
        """Take the old daemon's lock in-process and register its cleanup."""
        from super_agent import decide_watch as dw

        fh = self.lock_path.open("a+b")
        fh.write(b"\0")
        fh.flush()
        fh.seek(0)
        dw._os_lock(fh)                     # the old daemon's own primitive
        self.holders.append(fh)
        self.addCleanup(lambda: self.leave(fh))
        if record is not None:
            payload = (record if isinstance(record, bytes)
                       else json.dumps(record, ensure_ascii=False).encode("utf-8"))
            fh.seek(0)
            fh.truncate()
            fh.write(payload)
            fh.flush()
        return self.lock_path

    @staticmethod
    def leave(fh) -> None:
        """Drop one holder; the file stays behind, as a dead daemon leaves it."""
        from super_agent import decide_watch as dw

        try:
            fh.seek(0)
            dw._os_lock(fh, unlock=True)
        except (OSError, ValueError):
            pass
        fh.close()

    def release_all(self) -> None:
        for fh in list(self.holders):
            self.leave(fh)
        self.holders.clear()

    # ------------------------------------------------------------- the config
    def config(self):
        from super_agent import decide_watch as dw

        return dw.DecideWatchConfig(
            state_root=self.state,
            workspace_root=self.root,
            event_source=self.bus,
            heartbeat=lambda name, extra=None: None,
            inject_event=lambda path, body, port=0: None,
            ps_json=lambda script, timeout=60.0: (0, {}, ""),
            windowless_python=lambda: (os.sys.executable, ""),
            probe_session=lambda sid: None,
            send_transport=lambda sid, text, timeout=60.0: None,
            session_script=self.root / "session_client.py",
            liveness={"enabled": False, "rounds": 2, "interval_s": 600.0},
            liveness_state_path=self.state / "worker_liveness_state.json",
            sessions_path=self.state / "sessions.json",
            bind_path=self.state / "issue_sessions.json",
            ledger_path=self.state / "ledger.jsonl",
            lock_path=self.lock_path)

    def leg(self, lock_path: Path | None = None):
        """The leg under test, on this root - optionally asking another path."""
        config_obj = self.config()
        if lock_path is not None:
            config_obj = dataclasses.replace(config_obj, lock_path=lock_path)
        return c2.C2Leg({"engine": {"decide_watch_wait_s": 0.0}}, self.store,
                        bus=self.bus, decide_watch_config=config_obj,
                        wait_override=0.0)
