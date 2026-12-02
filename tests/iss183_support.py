"""#183 的验收脚手架：一个假 GitHub、一个真配置根，和两条 HTTP 出口。

为什么单独一个文件：三条场景（修订变更／过期答案／双标签冲突）要同一个
「真生产者 → 真引擎」的环境，把它放在测试文件里会让每个文件都抄一遍
``FakeGithub`` 与 state 根的装配，而抄第二遍时最容易抄错的是**隔离**——
``agent_config`` 在带私有 ``agent.json`` 的机器上会把 state 根指到部署目录，
一个忘了覆盖的测试就会读到真实运行态。

``FakeGithub`` 同时服务两个出口，这是本文件存在的核心理由：

* ``requirement_cli`` 发布／批准走 ``issue_transport.call``（写）；
* 引擎读 Issue 走 ``github.client.get``（读）。

两者共用一份内存评论表，所以「AT 真的发了一条评论、引擎真的读到了它」
是同一条链。两套夹具各写一份评论表时，测试会绿得毫无意义。

Run: ``python -m pytest tests/test_iss183_at_e2e.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from super_agent import (
    agent_config,
    config,
    requirement_cli,
    session_events,
    session_ledger,
)
from super_agent import flow as flow_mod
from super_agent import requirements as req
from super_agent.allowlist import ProjectAllowlist
from super_agent.engine import Engine
from super_agent.github import client as github_client
from super_agent.store import Store

REPO = "owner/demo"
ISSUE = 7
THREAD = f"{REPO}#{ISSUE}"
PROJECT = "demo"
AT_KEY = "at-demo-3f7c1a90"
SUP_KEY = "supervisor-demo-7c31ade2"
PM_KEY = "pm-demo-3f7c1a90"
QA_KEY = "qa-demo-3f7c1a90"
WK_KEY = "wk-demo-1b2c3d4e"


def package(revision=1, *, questions=None, objective="build X"):
    value = {
        "schema_version": 1, "requirement_id": THREAD, "revision": revision,
        "status": "clarifying" if questions else "ready", "objective": objective,
        "context_refs": [f"issue-{ISSUE}"], "scope": ["engine"],
        "out_of_scope": ["UI"], "constraints": ["serial"],
        "acceptance": ["approved example passes"],
        "negative_tests": ["stale revision is refused"], "risk_tier": "T1",
        "review_policy": {"plan_qa": False, "implementation_qa": True,
                          "worker_mode": "plan_and_implement", "test_level": "L1"},
        "open_questions": list(questions or []), "approval_ref": "",
        "updated_at": "test",
    }
    value["requirement_hash"] = req.requirement_hash(value)
    return value


def question_package(revision=1, *, question="core or full?", objective="build X"):
    """A package with one open question and the options the page renders.

    ``interaction`` must be in the package **before** the hash is computed:
    ``requirement_hash`` covers it, and the file's own hash is checked on
    publish - setting it afterwards is the "same revision, different semantics"
    the validator refuses.
    """
    value = package(revision, questions=[question], objective=objective)
    value["interaction"] = {"choice_mode": "single", "allow_custom": True,
                            "options": [{"id": "core", "label": "core",
                                         "description": "no admin UI"},
                                        {"id": "full", "label": "full"}]}
    value["requirement_hash"] = req.requirement_hash(value)
    return value


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeGithub:
    """One comment table behind both HTTP exits the code really uses."""

    def __init__(self, labels=("flow:at",)):
        self.comments: list[dict] = []
        self.labels = list(labels)
        self.next_id = 1000

    # ---- issue_transport.call (publish / approve writes) ------------------
    def call(self, method, path, payload=None, **_kwargs):
        if method == "GET" and path.startswith(f"/repos/{REPO}/issues/{ISSUE}/comments"):
            return self._page(path)
        if method == "GET" and path == f"/repos/{REPO}/issues/{ISSUE}":
            return self._issue()
        if method == "POST" and path == f"/repos/{REPO}/issues/{ISSUE}/comments":
            self.next_id += 1
            self.comments.append({"id": self.next_id,
                                  "body": str((payload or {}).get("body") or ""),
                                  "created_at": "2026-12-02T00:00:00Z"})
            return {"id": self.next_id}
        raise AssertionError(f"unexpected transport call {method} {path}")

    # ---- github.client.get (engine reads) -------------------------------
    def get(self, url, **_kwargs):
        path = url.split("api.github.com", 1)[1]
        if path.startswith(f"/repos/{REPO}/issues?"):
            return self._response([{"number": ISSUE, "labels": self._label_rows()}])
        if path.startswith(f"/repos/{REPO}/issues/{ISSUE}/comments"):
            return self._response(self._page(path))
        if path == f"/repos/{REPO}/issues/{ISSUE}":
            return self._response(self._issue())
        raise AssertionError(f"unexpected source read {path}")

    def _response(self, body):
        return SimpleNamespace(body=body, headers={}, status=200)

    def _label_rows(self):
        return [{"name": name} for name in self.labels]

    def _issue(self):
        return {"number": ISSUE, "title": "AT mode", "state": "open",
                "labels": self._label_rows()}

    def _page(self, path):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        page = int((query.get("page") or ["1"])[0])
        per_page = int((query.get("per_page") or ["100"])[0])
        start = (page - 1) * per_page
        return [{"id": row["id"], "body": row["body"],
                 "created_at": row["created_at"], "user": {"login": "writer"}}
                for row in self.comments[start:start + per_page]]


class Source:
    """The engine's view over :class:`FakeGithub` - a plain list, as before.

    ``paged`` returns a list, the pre-existing contract for a backend that
    makes no pagination claim: the list *is* the listing. Pagination claims
    belong to ``test_iss128_history_complete.py``, not here.
    """

    def __init__(self, github: FakeGithub):
        self.github = github
        self.flow_error = ""

    def issues(self, limit=20):
        return [ISSUE]

    def title(self, issue):
        return "AT mode"

    def comments(self, issue):
        from super_agent import markers
        return [{"id": row["id"], "issue": ISSUE, "body": row["body"],
                 "author": "writer", "created_at": row["created_at"],
                 "session_key": markers.read_session_token(row["body"])}
                for row in self.github.comments]

    def paged(self, issue, *, since_id=0, max_pages=10):
        return [row for row in self.comments(issue) if row["id"] > int(since_id or 0)]

    def flow(self, issue):
        if self.flow_error:
            raise flow_mod.FlowError(self.flow_error)
        return flow_mod.from_labels(self.github._label_rows())

    def issue_state(self, issue):
        return "open"


class Harness(unittest.TestCase):
    """A real config root, a real session stream, and the real producers.

    Everything below ``Engine`` is the production object; only the four
    functions that would reach the network are replaced (see :class:`Patched`).
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.github = FakeGithub()
        self.port = free_port()
        self._write_agent_config()
        self._env = contextlib.ExitStack()
        for name, value in (("SAFKC_AGENT_CONFIG", str(self.root / "agent.json")),
                            ("SESS_EVENTS_STATE_DIR", ""),
                            ("LWA_STATE_DIR", ""),
                            ("GITHUB_TOKEN", "stub-token")):
            self._env.enter_context(mock.patch.dict(os.environ, {name: value}))
        agent_config._reset_cache()
        self.addCleanup(agent_config._reset_cache)
        self.addCleanup(self._env.close)
        self.addCleanup(self.tmp.cleanup)
        self._write_allowlist()
        self._write_session_rows()

    # ------------------------------------------------------------- fixtures
    def _write_agent_config(self):
        (self.root / "agent.json").write_text(json.dumps({
            "paths": {"state_dir": str(self.state)},
            "github": {"repo": REPO, "source": "live",
                       "projects": {PROJECT: REPO}},
            "engine": {"session_state_dir": str(self.state),
                       "supervisor_keys": [SUP_KEY],
                       "at_question_port": self.port,
                       "archived_crosscheck": False,
                       "allowlist": ["issue_comment.created"]},
        }), encoding="utf-8")

    def _write_allowlist(self):
        self.allow = self.root / "allowlist.json"
        self.allow.write_text(json.dumps({
            "schema_version": 1,
            "defaults": {"mode": "assist", "creation_mode": "pm_created"},
            "projects": {PROJECT: {
                "repo": REPO, "cwd": ".", "mode": "assist",
                "creation_mode": "pm_created", "issues": [ISSUE],
                "at_mode": True,
                "actions": ["bus_inject", "collect", "reconcile", "archive"],
                "roles": ["worker", "qa", "pm", "at"]}}}), encoding="utf-8")

    def _write_session_rows(self):
        rows, seq = [], 0
        for sid, key, role in (("session_at", AT_KEY, "at"),
                               ("session_pm", PM_KEY, "pm"),
                               ("session_qa", QA_KEY, "qa"),
                               ("session_wk", WK_KEY, "worker")):
            seq += 1
            rows.append({"seq": seq, "type": session_events.CREATED,
                         "sid": sid, "key": key})
            seq += 1
            rows.append({"seq": seq, "type": session_events.BOUND,
                         "sid": sid, "key": THREAD, "role": role, "issue": ISSUE})
        (self.state / "events.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        (self.state / "sessions.json").write_text(json.dumps({
            AT_KEY: {"id": "session_at"}, PM_KEY: {"id": "session_pm"},
            QA_KEY: {"id": "session_qa"}, WK_KEY: {"id": "session_wk"},
        }), encoding="utf-8")
        cfg = self.cfg()
        for key, sid, role in ((AT_KEY, "session_at", "at"),
                               (WK_KEY, "session_wk", "worker")):
            session_ledger.bind_session(THREAD, role, sid, name=key, cfg=cfg)

    # ------------------------------------------------------------ machinery
    def cfg(self) -> dict:
        cfg = config.load(None, agent_config.overrides())
        # ``agent_config.overrides()`` maps only the keys the view declares, and
        # this one is not among them: left at its default the engine asks the
        # **live session service** about every sid (a read, but a network call
        # this file must not make) and, failing to be told, treats every binding
        # as archived. The stream is the only truth here.
        cfg["engine"]["archived_crosscheck"] = False
        return cfg

    def engine(self, source=None):
        cfg = self.cfg()
        cfg["mode"] = "assist"
        cfg["role"] = "supervisor"
        cfg["github"]["repo"] = REPO
        cfg["engine"]["max_comment_pages"] = 10
        return Engine(cfg, Store(self.state), source or Source(self.github), None,
                      project_allowlist=ProjectAllowlist(self.allow))

    def args(self, cmd: str, **extra):
        base = {"role": "", "project": PROJECT, "issue": ISSUE,
                "state_dir": str(self.state), "projects_file": "",
                "roles_file": "", "env_file": "", "allowlist": "",
                "config": "", "dry_run": False}
        base.update(extra)
        return SimpleNamespace(cmd=cmd, **base)

    def publish(self, value, *, session_key=AT_KEY) -> int:
        """Publish through ``requirement_cli`` - the AT's real write path.

        The role symbol is ``analyst``: ``at`` is the **key** prefix, not a
        role, and ``cmd_publish`` accepts either ``analyst`` or ``at`` only
        after ``_role`` has canonicalised the argument.
        """
        path = self.root / f"pkg-r{value['revision']}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        args = self.args("publish", role="analyst", file=str(path),
                         session_key=session_key, worker_name="",
                         summary="", question="")
        with contextlib.redirect_stdout(io.StringIO()):
            return requirement_cli.cmd_publish(args)

    def approve(self, value, *, session_key=SUP_KEY) -> int:
        args = self.args("approve", role="supervisor", session_key=session_key,
                         revision=value["revision"],
                         hash=value["requirement_hash"])
        with contextlib.redirect_stdout(io.StringIO()):
            return requirement_cli.cmd_approve(args)

    def deliver(self, value, cid, *, key="wk-probe-1"):
        self.github.comments.append({
            "id": cid, "created_at": "2026-12-02T00:00:01Z",
            "body": f"[WK:{key}] done\n{req.reference_marker(value)}"})

    def questions(self):
        return sorted((self.state / "atserve" / "questions").glob("*.json"))

    def assignment(self, engine, role="worker", seq=1):
        return engine.store.load_index()["assignments"][
            f"asg_{ISSUE}_{role}_{seq}"]


class Patched(Harness):
    """Both HTTP exits replaced; every other layer is the production one."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(requirement_cli.issue_cli, "_call",
                                  side_effect=self.github.call)
        patch.start()
        self.addCleanup(patch.stop)
        source_patch = mock.patch.object(github_client, "get",
                                         side_effect=self.github.get)
        source_patch.start()
        self.addCleanup(source_patch.stop)
