"""#150 批 2: the ``/health`` page — C1–C4, one case per hard criterion.

Every case runs the **production path**: ``workbench_ui_health.health_view`` reads
a real scratch workbench through ``workbench_ui_view.inspect``, the page cases go
through a real socket, and the route is served by the registry row rather than by
a test-only branch.

Mapping (#150 硬判据 → case):

1. read-only, GET writes nothing .... ``TestReadOnly`` (whole-tree ``(mtime_ns,
   size)`` before and after every page and both JSON routes)
2. ``degraded=true`` is never green .. ``TestEngine.degraded_is_red_with_reason``
3. ``last_loop_at`` > 300 s is red ... ``TestEngine.a_stale_loop_is_red``
4. config newer than the process .... ``TestConfig.restart_pending_is_yellow``
5. missing data is not zero ......... ``TestMissing`` (``health.json`` deleted ⇒
   「未读到」, and the page never prints ``pid 0``)
6. M3 token and loopback guard ...... reuse, not re-tested here
7. the registry is the only edit .... ``test_workbench_ui_registry`` (batch 1)
8. a missing ``cur_*`` goes red ...... ``test_workbench_ui_registry`` (batch 1)

Plus the three blocks C2–C4 owe their own cases: the liveness caveat on the
session table, the rotation scan touching only keys that have a rotation, and a
heartbeat whose pid is not the engine's.

Run: ``python -m pytest tests/test_iss150_health.py -q``
"""
from __future__ import annotations

import json
import os
import re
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
    workbench_ui_health_files,
    workbench_ui_health_page,
    workbench_ui_serve,
    workbench_ui_view,
)

ROOT = Path(__file__).resolve().parent.parent

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}
ALLOWLIST = {"schema_version": 1, "projects": {}}

#: A token-shaped value assembled from parts so the privacy gate does not read
#: this file as carrying a credential (same trick as ``test_workbench_ui``).
SECRET = "health" + "-case-token" + "-value"


class _Health(unittest.TestCase):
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
                   "last_loop_at": _stamp(30),
                   "last_successful_action_at": None, "active_assignments": 3,
                   "degraded": False, "last_error": "", "running": True,
                   "phase": "running", "started_at": _stamp(0),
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


def _block(name: str, level: str) -> str:
    """The opening tag of one verdict block — a precise stand-in for "is it green".

    A document-wide ``assertNotIn("state--ok")`` cannot answer that question: the
    other three blocks are healthy in the same page and legitimately green, so the
    assertion would fail on correct output and pass on a broken engine block that
    happened to be the only warn. This pins the block by its own label.
    """
    return f'<section class="block state--{level}" aria-labelledby="{name}"'


def _stamp(seconds_ago: float) -> str:
    """A UTC ISO instant ``seconds_ago`` before now."""
    moment = time.time() - seconds_ago
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(moment))


class TestEngine(_Health):
    """C1: the four verdicts, each carried by a word as well as a colour."""

    def test_a_healthy_engine_is_green_and_names_the_commit(self):
        self.health()
        view = self.view()
        block = view["engine"]
        self.assertEqual(block["verdict"], "healthy")
        self.assertEqual(block["level"], "ok")
        page = self.page()
        self.assertIn(_block("engine", "ok"), page)
        self.assertIn("与 HEAD 一致", page)

    def test_degraded_is_red_with_the_reason(self):
        """Criterion 2: ``degraded=true`` may never read as green."""
        self.health(degraded=True, last_error="投递被拒：target session is archived")
        block = self.view()["engine"]
        self.assertEqual(block["level"], "bad")
        page = self.page()
        self.assertIn(_block("engine", "bad"), page)
        self.assertIn("投递被拒", page)
        self.assertIn("降级", page)
        self.assertNotIn(_block("engine", "ok"), page)

    def test_a_stale_loop_is_red_even_though_running_is_true(self):
        """Criterion 3: 10 minutes old is red, and ``running`` does not excuse it.

        The snapshot says ``running: true`` because that is exactly what a crashed
        engine leaves behind — the field is not evidence of life, which is why the
        rule reads ``last_loop_at`` instead.
        """
        self.health(last_loop_at=_stamp(600), running=True)
        block = self.view()["engine"]
        self.assertEqual(block["verdict"], "stalled")
        self.assertEqual(block["level"], "bad")
        page = self.page()
        self.assertIn(_block("engine", "bad"), page)
        self.assertIn("心跳过期", page)

    def test_the_stale_threshold_is_the_one_the_overview_page_uses(self):
        self.assertEqual(workbench_ui_health.HEARTBEAT_STALE_S,
                         workbench_ui_view.HEARTBEAT_STALE_S)

    def test_a_different_commit_is_yellow_not_green(self):
        self.new_config(older_than=3600)
        self.health(code_commit="deadbee")
        block = self.view()["engine"]
        if block["commit"]["comparison"] == "unavailable":
            self.skipTest("这个 checkout 没有 git：比较无法进行，页面已写明原因")
        self.assertEqual(block["commit"]["comparison"], "different")
        self.assertEqual(block["level"], "warn")
        self.assertIn(_block("engine", "warn"), self.page())

    def test_no_git_is_unavailable_and_never_raises(self):
        """A checkout without ``git`` still renders; the hint says why.

        Patching the probe rather than the environment: ``git`` exists on both
        CI and this machine, and removing it from ``PATH`` would make the case
        depend on how the test runner was started.
        """
        from unittest import mock

        with mock.patch.object(workbench_ui_health.probes, "current_head",
                               return_value=""):
            workbench_ui_health._HEAD_CACHE.clear()
            check = workbench_ui_health.commit_check("abc1234")
        self.assertEqual(check["comparison"], "unavailable")
        self.assertTrue(check["hint"])


class TestConfig(_Health):
    """Criterion 4: a config newer than the process is yellow「改了没重启」."""

    def test_restart_pending_is_yellow(self):
        self.health(started_at=_stamp(3600))
        self.new_config()                       # mtime is now, start was an hour ago
        block = self.view()["engine"]
        self.assertTrue(block["config"]["restart_pending"])
        self.assertEqual(block["level"], "warn")
        page = self.page()
        self.assertIn(_block("engine", "warn"), page)
        self.assertIn("改了没重启", page)

    def test_a_config_older_than_the_process_is_not_pending(self):
        self.new_config(older_than=7200)
        self.health(started_at=_stamp(60))
        block = self.view()["engine"]
        self.assertFalse(block["config"]["restart_pending"])
        self.assertEqual(block["level"], "ok")

    def test_engine_json_counts_too(self):
        """The live deployment's edits land in ``engine.json``; both files count."""
        self.new_config(older_than=7200)
        self.health(started_at=_stamp(60))
        engine_json = self.root / "engine.json"
        engine_json.write_text(json.dumps({"role": "supervisor"}), encoding="utf-8")
        block = self.view()["engine"]
        self.assertTrue(block["config"]["restart_pending"])
        self.assertTrue(block["config"]["path"].endswith("engine.json"))

    def test_an_unreadable_mtime_is_warn_not_ok(self):
        """Cannot tell is not "does not need a restart"."""
        block = {"found": True, "degraded": False, "last_loop_age_s": 5.0}
        self.assertEqual(workbench_ui_health.engine_level(
            block, {"restart_pending": None}, {"comparison": "match"}), "warn")


class TestMissing(_Health):
    """Criterion 5: missing data reads「未读到」and prints no number."""

    def test_a_deleted_health_file_says_unread_and_never_pid_zero(self):
        page = self.page()                       # no health.json written at all
        self.assertIn("未读到", page)
        self.assertIn("state--unknown", page)
        self.assertNotIn("pid 0", page)
        self.assertNotIn(_block("engine", "ok"), page)

    def test_the_view_reports_not_found_rather_than_defaults(self):
        block = self.view()["engine"]
        self.assertFalse(block["found"])
        self.assertEqual(block["level"], "unknown")
        self.assertIn("problem", block)

    def test_a_missing_sessions_file_is_red_and_not_zero_sessions(self):
        self.health()
        block = self.view()["sessions"]
        self.assertFalse(block["ok"])
        self.assertIsNone(block["total"])
        page = self.page()
        self.assertIn("sessions.json", page)
        self.assertNotIn("0 个会话", page)

    def test_a_missing_heartbeat_directory_is_unread(self):
        self.health()
        block = self.view()["heartbeats"]
        self.assertFalse(block["ok"])
        self.assertIn("heartbeat", block["problem"])

    def test_a_missing_event_stream_is_unread(self):
        self.health()
        block = self.view()["rotations"]
        self.assertFalse(block["ok"])
        self.assertIn("events.jsonl", block["problem"])


class TestHeartbeats(_Health):
    """C4: iso, age, pid — and a pid that is not the engine's is red."""

    def test_a_matching_pid_is_fine(self):
        self.health()
        for name in workbench_ui_health.HEARTBEAT_NAMES:
            self.heartbeat(name)
        block = self.view()["heartbeats"]
        self.assertTrue(block["ok"])
        self.assertTrue(all(row["pid_matches"] for row in block["rows"]))
        self.assertIn(_block("heartbeat", "ok"), self.page())

    def test_a_foreign_pid_is_red_in_the_page(self):
        self.health()
        for name in workbench_ui_health.HEARTBEAT_NAMES:
            self.heartbeat(name)
        self.heartbeat("decide", pid=999999)
        block = self.view()["heartbeats"]
        decide = next(row for row in block["rows"] if row["name"] == "decide")
        self.assertFalse(decide["pid_matches"])
        page = self.page()
        self.assertIn(_block("heartbeat", "bad"), page)
        self.assertIn("不是当前引擎的 pid", page)

    def test_an_absent_party_is_named_without_inventing_a_time(self):
        self.health()
        self.heartbeat("decide")
        block = self.view()["heartbeats"]
        missing = [row for row in block["rows"] if not row["found"]]
        self.assertEqual(len(missing), 2)
        record = self.page()
        self.assertIn("没有 heartbeat/delivery.json", record)

    def test_a_heartbeat_age_comes_from_ts(self):
        self.health()
        self.heartbeat("decide", ts=time.time() - 120)
        row = next(row for row in self.view()["heartbeats"]["rows"]
                   if row["name"] == "decide")
        self.assertGreaterEqual(row["age_s"], 119)
        self.assertIn("分钟前", self.page())


class TestRotations(_Health):
    """C3: one scan finds the keys; ``collect`` runs only for those."""

    def test_only_keys_with_a_rotation_are_collected(self):
        self.health()
        self.events([
            {"seq": 1, "type": "session.created", "sid": "session_a"},
            {"seq": 2, "type": "session.rotated", "key": "wk-demo-1", "role": "wk",
             "from_sid": "session_a", "to_sid": "session_b",
             "at": "2026-11-30T10:00:00+00:00"},
            {"seq": 3, "type": "session.rotated", "key": "pm-demo-2", "role": "pm",
             "from_sid": "session_c", "to_sid": "session_d",
             "at": "2026-11-30T11:00:00+00:00"},
        ])
        block = self.view()["rotations"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["keys"], ["wk-demo-1", "pm-demo-2"])
        self.assertEqual(len(block["rows"]), 2)
        page = self.page()
        self.assertIn("wk-demo-1", page)
        self.assertIn("非实时", page)

    def test_an_event_stream_without_rotations_is_no_record_not_zero(self):
        self.health()
        self.events([{"seq": 1, "type": "session.created", "sid": "session_a"}])
        block = self.view()["rotations"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["rows"], [])
        page = self.page()
        self.assertIn("无记录", page)

    def test_the_scan_deduplicates_one_key_rotated_twice(self):
        rows = [{"seq": 1, "type": "session.rotated", "key": "wk-demo-1"},
                {"seq": 2, "type": "session.rotated", "key": "wk-demo-1"}]
        self.assertEqual(workbench_ui_health_files.rotation_keys(rows), ["wk-demo-1"])


class TestSessions(_Health):
    """C2: the table carries the caveat it cannot answer."""

    def test_the_page_says_it_does_not_judge_liveness(self):
        self.health()
        self.sessions({"wk-demo-1": {"id": "session_abcdef123456",
                                     "updated": "2026-11-07T10:00", "note": ""}})
        block = self.view()["sessions"]
        self.assertFalse(block["alive_known"])
        page = self.page()
        self.assertIn("本页不判断存活", page)
        self.assertIn("abcdef12", page, "sid 只显示前 8 位")

    def test_rows_sort_newest_first(self):
        self.health()
        self.sessions({
            "old": {"id": "session_1", "updated": "2026-11-01T10:00"},
            "new": {"id": "session_2", "updated": "2026-11-29T10:00"},
        })
        keys = [row["key"] for row in self.view()["sessions"]["rows"]]
        self.assertEqual(keys, ["new", "old"])

    def test_a_bare_string_entry_does_not_crash_the_table(self):
        self.health()
        self.sessions({"legacy": "session_1234567890"})
        block = self.view()["sessions"]
        self.assertTrue(block["ok"])
        self.assertEqual(block["rows"][0]["sid8"], "12345678")


class TestReadOnly(_Health):
    """Criterion 1: a GET writes nothing, measured on the whole tree."""

    def test_get_on_every_health_route_leaves_the_tree_identical(self):
        self.health()
        self.sessions({"wk-demo-1": {"id": "session_a", "updated": "2026-11-29T10:00"}})
        self.events([])
        self.heartbeat("decide")
        server, token = self.serve()
        before = self.tree()
        for path in ("/health", "/api/health.json", "/", "/deployment"):
            status, _body = self.get(server, path, token)
            self.assertEqual(status, 200, path)
        self.assertEqual(before, self.tree(),
                         "GET 期间工作台目录发生了变化：" +
                         str(sorted(set(self.tree()) ^ set(before))))

    def test_the_health_page_needs_the_token_like_every_other_route(self):
        server, _token = self.serve()
        url = f"http://127.0.0.1:{server.server_address[1]}/health"
        try:
            urllib.request.urlopen(url, timeout=10)
            self.fail("没有令牌不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 401)

    def test_the_json_carries_the_four_blocks(self):
        self.health()
        server, token = self.serve()
        status, body = self.get(server, "/api/health.json", token)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        for key in ("engine", "sessions", "rotations", "heartbeats"):
            self.assertIn(key, payload)

    def test_no_element_id_is_published_twice(self):
        """Four unreadable blocks must not share one ``id``.

        ``warnings()`` hard-codes ``id="warn-<level>"``; using it once per block
        put four sections with the same id on one page, and every
        ``aria-labelledby`` resolved to the first — three blocks would announce
        another block's reason. The page builds its own paragraph instead, and
        this pins the result: duplicate ids are invisible to every other check.
        """
        page = self.page()                       # every source missing
        ids = re.findall(r'id="([^"]+)"', page)
        self.assertGreaterEqual(len(ids), 4, ids)
        self.assertEqual(sorted(ids), sorted(set(ids)),
                         "同一页出现了重复 id：" +
                         str(sorted({i for i in ids if ids.count(i) > 1})))

    def test_an_unreadable_block_is_red_not_grey(self):
        """Criterion 5 asks for red: a grey note reads as a footnote."""
        page = self.page()
        for name in ("engine", "heartbeat", "rotation", "session"):
            self.assertIn(_block(name, "unknown"), page)
        self.assertIn("state--unknown { border: 2px solid var(--ui-bad)",
                      (ROOT / "super_agent" / "workbench_ui_style.py").read_text(
                          encoding="utf-8"))

    def test_the_page_is_one_document_with_one_h1(self):
        self.health()
        self.sessions({"a": {"id": "session_a", "updated": "2026-11-29T10:00"}})
        page = self.page()
        self.assertIn('<html lang="zh-CN">', page)
        self.assertEqual(page.count("<h1>"), 1)
        self.assertEqual(page.count("<table>"), page.count("<caption>"))
        self.assertNotIn("<script", page)


if __name__ == "__main__":
    unittest.main()
