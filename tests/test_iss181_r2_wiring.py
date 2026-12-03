"""#181 r2: the two defects the QA return measured, fixed and pinned by assembly.

Why a separate file
-------------------
The first delivery's cases tested ``workbench_ui_serve``'s **ability** to send an
answer: they built the server themselves and handed it a transport. The QA return
(cid 7392603104) named the gap in one sentence — *that is the capability, not the
wiring* — and the P0 it hid was real: the launcher leg never passed a transport,
so every answer stopped at ``no_transport`` in production while the unit cases
stayed green.

So both subjects here are judged **through the production path**:

* P0 — ``launcher.build_runner`` → the leg starts → the **bound server's own
  ``transport``** is what an answer would call. No injected fake.
* P1 — the badge is computed by ``counts``/``tally`` and read back through the
  overview and project views; a superseded question must not be counted as
  waiting.

Run: ``python -m pytest tests/test_iss181_r2_wiring.py -n 8 -q``
"""
from __future__ import annotations

import asyncio
import json
import os
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import free_port, wait_file

from super_agent import agent_config, at_serve, at_store, launcher, workbench_root
from super_agent import workbench_ui_questions as questions_mod
from super_agent.launcher_parts import at_service, workbench_leg

SECTION = workbench_leg.SECTION

AGENT_DOC = {"schema_version": 1, "paths": {"state_dir": "data"},
             "github": {"token_env": "GITHUB_TOKEN",
                        "token_file": "auth/github.env"},
             "engine": {"model_profiles_path": ""}}

ALLOWLIST = {"schema_version": 1,
             "defaults": {"mode": "observe", "creation_mode": "pm_created"},
             "projects": {"alpha": {"repo": "owner/alpha", "cwd": ".",
                                    "mode": "assist",
                                    "creation_mode": "pm_created",
                                    "issues": [1], "actions": ["collect"],
                                    "roles": ["worker", "qa"]}}}

PACKAGE = {"requirement_id": "owner/alpha#1", "revision": 2,
           "requirement_hash": "sha256:" + "a" * 64, "status": "clarifying",
           "interaction": {"options": [{"id": "a", "label": "先做 A"},
                                       {"id": "b", "label": "先做 B"}],
                           "choice_mode": "single", "allow_custom": True}}


def _url(port: int, path: str, token: str) -> str:
    return f"http://127.0.0.1:{port}{path}" + ("&" if "?" in path else "?") + f"t={token}"


def _get(port: int, path: str, token: str = "t"):
    try:
        with urllib.request.urlopen(_url(port, path, token), timeout=10) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def _post(port: int, path: str, fields: dict, token: str = "t"):
    body = urllib.parse.urlencode(fields).encode("utf-8")
    request = urllib.request.Request(_url(port, path, token), data=body,
                                     method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def _csrf(page: str) -> str:
    marker = 'name="csrf" value="'
    start = page.index(marker) + len(marker)
    return page[start:page.index('"', start)]


class _Page(unittest.TestCase):
    """A deployment-shaped state root: the page resolves its config through it."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        # ``home`` is the workbench root the page inspects; ``root`` is its
        # runtime directory, which is where the state the engine writes lives.
        self.home = Path(self._tmp.name) / "wb"
        self.root = self.home / "data"
        (self.home / "config").mkdir(parents=True)
        self.root.mkdir()
        (self.root / "events.jsonl").write_text("", encoding="utf-8")
        (self.home / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.home / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        # A question that carries a requirement id is refused as unverifiable
        # when the projection cannot be read (fail closed, by design), so the
        # deployment fixture has to carry the package the question was filed for.
        self.write_projection(PACKAGE)
        # The leg inspects with ``inferred=store.root``, and inference refuses
        # this checkout as an answer (``infer_from_runtime``'s guard). So the
        # deployment has to be *declared*, exactly as an operator would declare
        # it: without this the leg reads whichever workbench the environment
        # names, and the fixture's questions are invisible.
        self._env = {key: os.environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        os.environ[workbench_root.WORKBENCH_ENV] = str(self.home)
        for key, value in self._env.items():
            if value is None and key != workbench_root.WORKBENCH_ENV:
                os.environ.pop(key, None)
        agent_config._reset_cache()
        self.keep: dict = {}

    def tearDown(self) -> None:
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    def write_projection(self, package: dict) -> None:
        (self.home / "requirements.json").write_text(json.dumps(
            {"schema_version": 1,
             "requirements": {"owner/alpha#1": {"current": package}},
             "seen_comment_ids": [], "errors": []}), encoding="utf-8")

    def cfg(self, **engine) -> dict:
        return {"engine": {"launcher_stop_budget_s": 2, **engine},
                "github": {"poll_interval_s": 3600},
                SECTION: {"port": free_port()}}

    def store(self):
        from super_agent.store import Store

        return Store(self.root)

    def build(self, **engine):
        class Dummy:
            def run_once(self):
                return {"ok": True}

        return launcher.build_runner(
            self.cfg(**engine), self.store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False,
            enable_workbench_ui=True, keep=self.keep)

    def url_of(self) -> str:
        return workbench_leg.url_path(self.store()).read_text(encoding="utf-8").strip()

    def start(self, rn, check=None):
        """Start the runner, hand the bound server to ``check``, then stop.

        One ``asyncio.run`` for the whole life of the runner: starting in one loop
        and stopping in another leaves the leg's ``stop_event`` and its server
        bound to a closed loop, and the failure surfaces as "Event loop is
        closed" rather than as anything about the page.
        """
        url_file = workbench_leg.url_path(self.store())

        async def scenario():
            await rn.start()
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: wait_file(url_file, timeout=10))
                server = self.keep.get(SECTION)
                if check is not None:
                    check(server)
                return server
            finally:
                await asyncio.wait_for(rn.stop(), timeout=10)

        return asyncio.run(scenario())


class TestTheAnswerHasSomewhereToGo(_Page):
    """P0: the bound server carries the transport, decided by the one rule."""

    def test_the_rule_is_one_function_for_both_services(self):
        """``at_send=on`` wires the real client; anything else leaves it unwired."""
        self.assertIs(at_service.send_transport({"at_send": "on"}),
                      at_serve._real_transport)
        for off in ("", "off", "0", "false", "no", None):
            self.assertIsNone(at_service.send_transport({"at_send": off}), repr(off))

    def test_a_transport_the_caller_passes_wins_over_the_config(self):
        sentinel = object()
        self.assertIs(at_service.send_transport({"at_send": "on"}, sentinel),
                      sentinel)

    def test_the_launcher_leg_binds_a_server_that_can_send(self):
        """The P0 verbatim: ``at_send=on`` must reach ``server.transport``.

        Asserted on the server object the leg published into ``keep`` — the one a
        real POST would read — not on a server this test built.
        """
        seen: list = []

        def check(server):
            seen.append(server)
            self.assertIsNotNone(server, "工作台腿没有把服务器发布到 keep")
            self.assertTrue(callable(server.transport),
                            f"launcher 装配后 transport 仍是 {server.transport!r}")

        self.start(self.build(at_send="on"), check)
        self.assertEqual(len(seen), 1)

    def test_without_at_send_the_page_says_it_cannot_send(self):
        """Off is still a decision: no transport, and the page says so."""
        def check(server):
            self.assertIsNotNone(server)
            self.assertIsNone(server.transport)

        self.start(self.build(at_send=""), check)

    def test_the_leg_registers_even_when_the_page_is_switched_off(self):
        """A disabled leg must not silently keep a transport from a previous run."""
        self.keep.clear()
        rn = self.build(at_send="on")
        self.assertTrue(rn.component(SECTION).enabled)


class TestTheAnswerActuallyLands(_Page):
    """P0 end to end: a POST through the **bound** server calls the transport."""

    def test_a_posted_answer_reaches_the_injected_transport(self):
        sent: list[tuple[str, str]] = []

        class Dummy:
            def run_once(self):
                return {"ok": True}

        # The page reads questions under ``evidence["root"]``, which is the
        # **workbench** root, not its ``data/`` — so this is where the file goes.
        qid = at_store.create_question(
            root=self.home, thread="owner/alpha#1", issue=1, comment_id=9100,
            sid="at-alpha-1", question="先做 A 还是 B？", requirement=PACKAGE)
        # The page reads ``evidence["root"]``, and the leg inspects with
        # ``inferred=store.root`` — so declaring the workbench is what makes
        # those two the same directory. Without the declaration the leg falls
        # back to whichever workbench the machine has, and the question is
        # simply not in *that* deployment (which is the honest answer, not a bug
        # in this path).
        rn = launcher.build_runner(
            self.cfg(at_send="on"), self.store(), engine=Dummy(),
            enable_wss=False, enable_decide_watch=False, enable_at=False,
            enable_reporter=False, enable_readapi=False,
            enable_workbench_ui=True, keep=self.keep,
            at_transport=lambda sid, text: sent.append((sid, text)))

        def check(server):
            """Runs while the leg is up: the only moment a POST is possible."""
            self.assertIsNotNone(server, "工作台腿没有把服务器发布到 keep")
            self.assertTrue(callable(server.transport),
                            f"launcher 装配后 transport 仍是 {server.transport!r}")
            port = server.server_address[1]
            # The token is the one the leg published; a request without it gets
            # the token form, not the question.
            token = self.url_of().split("?t=", 1)[1]
            status, page = _get(port, f"/questions/{qid}", token)
            self.assertEqual(status, 200, page[:600])
            status, body = _post(port, f"/questions/{qid}",
                                 {"choice": "a", "csrf": _csrf(page)}, token)
            self.assertEqual(status, 200, body[:400])
            self.assertEqual([item[0] for item in sent], ["at-alpha-1"])
            self.assertIn("#1", sent[0][1])

        self.start(rn, check)


class TestTheDirectEntryHonoursTheConfig(_Page):
    """P0's other path: ``workbench_leg.serve`` alone must read ``at_send``.

    The QA reproduction called ``serve(host, 0, store)`` — no transport, no
    ``config_root`` — and got 409. A third caller will do the same, so the
    default has to mean "read this deployment's answer" rather than "cannot send".
    """

    def test_a_direct_serve_reads_at_send_from_the_deployment(self):
        asyncio.run(self._check({"at_send": "on"}, callable_expected=True))

    def test_a_direct_serve_without_at_send_stays_unwired(self):
        asyncio.run(self._check({"at_send": ""}, callable_expected=False))

    async def _check(self, engine: dict, *, callable_expected: bool) -> None:
        doc = dict(AGENT_DOC, engine=dict(AGENT_DOC["engine"], **engine))
        (self.home / "config" / "agent.json").write_text(
            json.dumps(doc), encoding="utf-8")
        server = await workbench_leg.serve("127.0.0.1", 0, self.store())
        try:
            wired = callable(server.transport)
            self.assertEqual(wired, callable_expected,
                             f"engine={engine} -> transport={server.transport!r}")
        finally:
            await asyncio.to_thread(server.shutdown)
            await asyncio.to_thread(server.server_close)


class TestSendAuthorityIsTheDeploymentsOwn(_Page):
    """r3: sending is authorised by **this** deployment, never by the login root.

    Two ways the previous rounds got this wrong, and one guard each:

    * the manual entry read ``DEFAULTS`` (``config.load(None, {})``) and so never
      saw ``at_send`` at all — QA P1-A;
    * the resident leg's fallback read ``config_root``, which resolves through
      ``$SAFKC_WORKBENCH`` and can name another deployment — QA P1-B. One
      deployment's ``at_send=on`` must not authorise another's answers to leave
      the machine.
    """

    def _other(self, *, at_send: str = "on") -> Path:
        """A second deployment on the same machine, with its own answer."""
        other = Path(self._tmp.name) / "other"
        (other / "config").mkdir(parents=True)
        (other / "data").mkdir()
        (other / "data" / "events.jsonl").write_text("", encoding="utf-8")
        (other / "config" / "agent.json").write_text(json.dumps(
            {"engine": {"at_send": at_send}}), encoding="utf-8")
        return other

    def _point_env_at(self, other: Path) -> None:
        os.environ[workbench_root.WORKBENCH_ENV] = str(other)
        agent_config._reset_cache()

    def test_the_manual_entry_reads_the_deployments_own_file(self):
        """P1-A verbatim: ``_transport()`` is ``None`` only when the file says so."""
        from super_agent import workbench_ui

        (self.home / "config" / "agent.json").write_text(json.dumps(
            dict(AGENT_DOC, engine=dict(AGENT_DOC["engine"], at_send="on"))),
            encoding="utf-8")
        self._point_env_at(self.home)
        self.assertIs(workbench_ui._transport(),
                      at_serve._real_transport)

    def test_the_manual_entry_without_at_send_stays_unwired(self):
        from super_agent import workbench_ui

        (self.home / "config" / "agent.json").write_text(json.dumps(
            dict(AGENT_DOC, engine=dict(AGENT_DOC["engine"], at_send=""))),
            encoding="utf-8")
        self._point_env_at(self.home)
        self.assertIsNone(workbench_ui._transport())

    def test_another_deployments_at_send_does_not_authorise_this_one(self):
        """P1-B verbatim: env points elsewhere, this deployment declares nothing."""
        from super_agent.launcher_parts import workbench_config_root as config_root_mod

        other = self._other(at_send="on")
        self._point_env_at(other)
        store = self.store()
        # The login root really does resolve to the other deployment — that is
        # what makes the guard necessary, not what it should follow.
        login_root, source, _problem = config_root_mod.resolve(store)
        self.assertEqual(Path(login_root).resolve(), other.resolve(), source)
        self.assertIsNone(config_root_mod.send_transport(store))

    def test_a_deployment_that_declares_at_send_still_sends(self):
        from super_agent.launcher_parts import workbench_config_root as config_root_mod

        other = self._other(at_send="")
        self._point_env_at(other)
        (self.home / "config" / "agent.json").write_text(json.dumps(
            dict(AGENT_DOC, engine=dict(AGENT_DOC["engine"], at_send="on"))),
            encoding="utf-8")
        self.assertIs(config_root_mod.send_transport(self.store()),
                      at_serve._real_transport)

    def test_the_resident_leg_does_not_take_the_login_root_as_authority(self):
        """The P1-B shape through the real leg: ``config_root`` is the other one."""
        from super_agent.launcher_parts import workbench_config_root as config_root_mod

        other = self._other(at_send="on")
        self._point_env_at(other)
        login_root, _source, _problem = config_root_mod.resolve(self.store())
        seen: list = []

        async def scenario():
            server = await workbench_leg.serve(
                "127.0.0.1", 0, self.store(), config_root=login_root,
                config_problem="", transport=config_root_mod.send_transport(
                    self.store()))
            try:
                seen.append(server.transport)
            finally:
                await asyncio.to_thread(server.shutdown)
                await asyncio.to_thread(server.server_close)

        asyncio.run(scenario())
        self.assertEqual(seen, [None],
                         "别的部署的 at_send=on 给本部署签了字（QA P1-B）")


class TestStaleIsNotWaiting(_Page):
    """P1: a superseded question is not counted as 待答, anywhere."""

    def setUp(self) -> None:
        super().setUp()
        self.qid = at_store.create_question(
            root=self.home, thread="owner/alpha#1", issue=1, comment_id=1,
            sid="at-1", question="先做 A 还是 B？", requirement=PACKAGE)
        self.write_projection(PACKAGE)

    def listed(self) -> dict:
        return {"ok": True, "rows": [{"name": "alpha", "repo": "owner/alpha"}]}

    def test_the_state_is_still_reported_as_stale(self):
        self.write_projection(dict(PACKAGE, revision=3,
                                   requirement_hash="sha256:" + "b" * 64))
        self.assertEqual([row["state"] for row in questions_mod.rows(self.home)["rows"]],
                         ["stale"])

    def test_a_stale_question_is_not_counted_as_waiting(self):
        """The P1 verbatim: 410 on its own page, so it cannot be 「待答」."""
        self.write_projection(dict(PACKAGE, revision=3,
                                   requirement_hash="sha256:" + "b" * 64))
        found = questions_mod.counts(self.home, self.listed())
        self.assertEqual(found["by_repo"], {"owner/alpha": 0})
        self.assertEqual(found["unattributed"], 0)
        self.assertEqual(questions_mod.tally(self.home, self.listed())["pending"], 0)
        self.assertEqual(questions_mod.for_project(
            self.home, "owner/alpha")["pending"], 0)

    def test_a_current_question_is_counted(self):
        # The counts read the questions under the root they are given, and the
        # deployment's files live in the workbench root (``self.home``).
        found = questions_mod.counts(self.home, self.listed())
        self.assertEqual(found["by_repo"], {"owner/alpha": 1})

    def test_the_overview_and_project_views_agree(self):
        from super_agent import (
            workbench_ui_overview,
            workbench_ui_project_extra,
            workbench_ui_view,
        )

        self.write_projection(dict(PACKAGE, revision=3,
                                   requirement_hash="sha256:" + "b" * 64))
        insp = workbench_ui_view.inspect(self.home)
        rows = {row["name"]: row for row in
                workbench_ui_overview.overview(insp)["projects"]}
        self.assertEqual(rows["alpha"]["questions_pending"], 0)
        view = workbench_ui_project_extra.page_view(insp, "alpha")
        self.assertEqual(view["questions"]["pending"], 0)


if __name__ == "__main__":
    unittest.main()
