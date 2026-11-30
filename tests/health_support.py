"""A scratch workbench for the ``/health`` cases (#150 批 2).

Why a module and not a per-file copy: ``Health`` is a full fixture — a workbench
skeleton, a health snapshot, a session table, an event stream, heartbeat files,
and a bound server — and both test files use all of it. Two copies of a fixture
is how one of them quietly stops matching the product.

Two details in :meth:`Health.setUp` are load-bearing rather than tidiness:

* **the floor document is back-dated.** ``config/agent.json`` written "now" has an
  mtime a fraction of a second *after* any ``started_at`` the snapshot records,
  and every otherwise-healthy case would read 「改了没重启」 — criterion 4 firing
  on the fixture instead of on the condition under test. ``new_config()`` is the
  one call that makes it fresh again.
* **the HEAD cache is cleared** in setUp and tearDown: the comparison shells out
  once and reuses the answer for a minute, so without this one case's answer
  stands in for the next.
"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from super_agent import (
    agent_config,
    workbench_ui_health,
    workbench_ui_health_page,
    workbench_ui_serve,
    workbench_ui_view,
)

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}
ALLOWLIST = {"schema_version": 1, "projects": {}}

#: The checkout, for the two cases that read a source file (a style token, a
#: helper). ``tests/conftest.py`` already puts it on ``sys.path``.
ROOT = Path(__file__).resolve().parent.parent

class Health(unittest.TestCase):
    """A scratch workbench; nothing here touches the real one."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash", "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(json.dumps(ALLOWLIST), encoding="utf-8")
        # The floor document is back-dated: written "now", its mtime would sit a
        # fraction of a second after any ``started_at`` this file records, and
        # every otherwise-healthy case would read 「改了没重启」 for the wrong
        # reason. ``new_config()`` is the one call that makes it fresh again.
        self._age(self.root / "config" / "agent.json", 7200)
        self._saved = {key: os.environ.get(key) for key in (
            agent_config.ENV_FILE, "SAFKC_WORKBENCH")}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()
        # The HEAD comparison shells out once and caches for a minute; clearing
        # it here keeps one case's answer from standing in for the next.
        workbench_ui_health._HEAD_CACHE.clear()

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        workbench_ui_health._HEAD_CACHE.clear()
        self._tmp.cleanup()

    # --------------------------------------------------------------- fixtures
    def _age(self, path: Path, seconds: float) -> None:
        moment = time.time() - seconds
        os.utime(path, (moment, moment))

    def health(self, **fields) -> None:
        """A snapshot that reads ``healthy`` unless a field is overridden."""
        payload = {"pid": os.getpid(), "mode": "observe",
                   "last_loop_at": stamp(30),
                   "last_successful_action_at": None, "active_assignments": 3,
                   "degraded": False, "last_error": "", "running": True,
                   "phase": "running", "started_at": stamp(0),
                   "code_commit": workbench_ui_health.live_head() or "abc1234",
                   "worktree_dirty": False, "bus_last_error": ""}
        payload.update(fields)
        (self.root / "data" / "health.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def sessions(self, table: dict) -> None:
        (self.root / "state" / "sessions.json").write_text(
            json.dumps(table, ensure_ascii=False), encoding="utf-8")

    def events(self, rows: list[dict]) -> None:
        (self.root / "data" / "events.jsonl").write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8")

    def heartbeat(self, name: str, **fields) -> None:
        directory = self.root / "data" / "heartbeat"
        directory.mkdir(exist_ok=True)
        payload = {"ts": time.time(), "iso": "2026-11-30T12:00:00",
                   "pid": os.getpid(), "boot_id": "b", "state_dir": str(self.root / "data")}
        payload.update(fields)
        (directory / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    def new_config(self, *, older_than: float | None = None) -> None:
        """Rewrite ``agent.json``; ``older_than`` back-dates it by that many s."""
        path = self.root / "config" / "agent.json"
        path.write_text(json.dumps(AGENT_DOC), encoding="utf-8")
        if older_than is not None:
            self._age(path, older_than)

    def view(self) -> dict:
        return workbench_ui_health.health_view(workbench_ui_view.inspect(self.root))

    def page(self) -> str:
        return workbench_ui_health_page.render_health(self.view())

    def tree(self) -> dict:
        return {path.relative_to(self.root).as_posix():
                (path.stat().st_mtime_ns, path.stat().st_size)
                for path in sorted(self.root.rglob("*"))}

    def serve(self, *, token: str = "tok-1234567890"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=lambda: workbench_ui_view.inspect(self.root))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, token: str) -> tuple[int, str]:
        url = f"http://127.0.0.1:{server.server_address[1]}{path}?t={token}"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


__all__ = ["AGENT_DOC", "ALLOWLIST", "ROOT", "Health", "section_tag",
           "stamp"]


def section_tag(name: str, level: str) -> str:
    """The opening tag of one verdict block — a precise stand-in for "is it green".

    A document-wide ``assertNotIn("state--ok")`` cannot answer that question: the
    other three blocks are healthy in the same page and legitimately green, so the
    assertion would fail on correct output and pass on a broken engine block that
    happened to be the only warn. This pins the block by its own label.
    """
    return f'<section class="block state--{level}" aria-labelledby="{name}"'


def stamp(seconds_ago: float) -> str:
    """A UTC ISO instant ``seconds_ago`` before now."""
    moment = time.time() - seconds_ago
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(moment))
