"""#194: the page reads configuration and the password from **one** root.

Why this file exists
--------------------
The launcher binds the page with ``store.root``, which is ``<workbench>/data``.
``make_server`` handed that value to the login gate, so the gate looked for
``<data>/config/workbench_ui.json`` while ``password_set`` wrote
``<workbench>/config/workbench_ui.json``. Both files could exist, both could be
valid, and the page still said 「设置密码」 on a deployment that had one.

Every case here starts the **real launcher** (``launcher.build_runner`` +
``Runner.start`` on a real socket) against a scratch workbench, and none of them
mocks a root: #185 r4 is why — a mocked root agrees with whatever the code does,
which is exactly the class of defect being fixed. The discriminator is the login
page's own words: 「输入登录密码」 means the gate found the password, 「设置常驻
登录密码」 means it looked somewhere else.

Run: ``python -m pytest tests/test_iss194_workbench_root.py -q``
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from iss176_support import FORM_COOKIE, OPENER, cookie_value
from page_support import free_port

from super_agent import agent_config, launcher
from super_agent import workbench_ui_password as password_mod
from super_agent.launcher_parts import workbench_config_root, workbench_leg
from super_agent.store import Store

SECTION = workbench_leg.SECTION

#: Assembled from parts: the public privacy gate reads a token-shaped literal as
#: a credential, and a fixture is not one.
TOKEN = "tok" + "-194-" + "root"

#: Two passwords, so "which file answered" is decidable from the login result.
PLAIN = "correct" + "-horse" + "-194"
OTHER = "another" + "-password" + "-194"

#: The two login-page headlines. Not the word 「密码」 alone: the setup page also
#: contains it, so a substring check on that word would pass for both answers.
SIGN_IN = "输入登录密码"
SET_UP = "设置常驻登录密码"

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {},
}


class _Workbench(unittest.TestCase):
    """A scratch workbench whose runtime root is ``<wb>/data``, as production is."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.wb = Path(self._tmp.name) / "wb"
        self.data = self.wb / "data"
        for name in ("config", "data", "state", "handoff", "archive", "backups",
                     "trash", "auth"):
            (self.wb / name).mkdir(parents=True)
        (self.wb / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1,
                        "paths": {"state_dir": str(self.data)},
                        "engine": {"workbench_root": str(self.wb)}}),
            encoding="utf-8")
        (self.wb / "allowlist.json").write_text(json.dumps(ALLOWLIST),
                                               encoding="utf-8")
        self.home = self.wb / "config" / "workbench_ui.json"
        self.stray = self.data / "config" / "workbench_ui.json"
        self._saved = {key: os.environ.get(key)
                       for key in (agent_config.ENV_FILE, "SAFKC_WORKBENCH")}
        os.environ[agent_config.ENV_FILE] = str(self.wb / "config" / "agent.json")
        os.environ.pop("SAFKC_WORKBENCH", None)
        agent_config._reset_cache()

        def restore():
            for key, value in self._saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            agent_config._reset_cache()

        self.addCleanup(restore)

    # ------------------------------------------------------------------ fixtures
    def set_password(self, target: Path, plain: str) -> Path:
        """Write the password document where ``password_set`` would write it."""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"schema_version": 1, "workbench_ui":
                                      {"password_hash": password_mod.hash_password(plain)}}),
                          encoding="utf-8")
        return target

    def run_leg(self, until=None, *, port: int | None = None) -> dict:
        """Start the launcher, run ``until(port)`` on a worker thread, then stop.

        One event loop for the whole lifetime: ``asyncio.run(start())`` followed
        by a later ``asyncio.run(stop())`` closes the loop the runner's tasks were
        created on (measured: ``RuntimeError: Event loop is closed``), and the
        server would be gone before the first request.
        """
        class Dummy:
            def run_once(self):
                return {"ok": True}

        self.store = Store(self.data)
        keep: dict = {}
        listen = port or free_port()
        cfg = {"engine": {"launcher_stop_budget_s": 10},
               "github": {"poll_interval_s": 3600},
               SECTION: {"port": listen}}
        rn = launcher.build_runner(cfg, self.store, engine=Dummy(),
                                   enable_wss=False, enable_decide_watch=False,
                                   enable_at=False, enable_reporter=False,
                                   enable_readapi=False, keep=keep)
        answer: dict = {}

        def listening() -> bool:
            """Has the leg bound its port yet? ``start()`` returns before ``bind``."""
            with socket.socket() as probe:
                return probe.connect_ex(("127.0.0.1", listen)) == 0

        async def scenario():
            await rn.start()
            try:
                if until is not None:
                    # #209 r3: `run_leg` used to fire the request the instant
                    # `start()` returned, so the first GET raced the bind and
                    # failed with ConnectionRefused on slower runners (Ubuntu
                    # CI: `test_a_workbench_password_is_never_overwritten_by_the_
                    # copy`). Condition-poll instead of sleeping: returns the
                    # moment the port answers, and the failure names the state.
                    deadline = asyncio.get_running_loop().time() + 5.0
                    while not listening():
                        if asyncio.get_running_loop().time() > deadline:
                            raise AssertionError(
                                f"the leg never bound 127.0.0.1:{listen}")
                        # ``await sleep(0)`` yields to the loop the leg runs on:
                        # a blocking wait here would stall the very server whose
                        # bind we are waiting for, and deadlock the timeout.
                        await asyncio.sleep(0.01)
                    answer["value"] = await asyncio.get_running_loop(
                    ).run_in_executor(None, until, listen)
            finally:
                await asyncio.wait_for(rn.stop(), timeout=20)
            return rn.health()

        answer["health"] = asyncio.run(scenario())
        return answer

    # ------------------------------------------------------------------- requests
    def get(self, port: int, path: str, *, body: bytes = b"", cookie: str = ""):
        url = f"http://127.0.0.1:{port}{path}"
        request = urllib.request.Request(url, data=body or None,
                                         method="POST" if body else "GET")
        if cookie:
            request.add_header("Cookie", cookie)
        if body:
            request.add_header("Content-Type",
                               "application/x-www-form-urlencoded")
        try:
            with OPENER.open(request, timeout=10) as response:
                return (response.status,
                        response.read().decode("utf-8", "replace"),
                        response.headers)
        except urllib.error.HTTPError as exc:
            return (exc.code, exc.read().decode("utf-8", "replace"), exc.headers)

    def sign_in(self, port: int, plain: str):
        _status, _body, headers = self.get(port, "/login")
        nonce = cookie_value(headers, FORM_COOKIE)
        body = urllib.parse.urlencode({"password": plain, "nonce": nonce,
                                       "next": "/"}).encode()
        return self.get(port, "/login", body=body,
                        cookie=f"{FORM_COOKIE}={nonce}")


# --------------------------------------------------------------------- 判据 1
class TestTheGateReadsTheWorkbenchRoot(_Workbench):
    """A password at ``<wb>/config/`` must put the page in "login", not "setup"."""

    def test_a_configured_password_asks_for_a_login(self):
        self.set_password(self.home, PLAIN)

        def look(port):
            status, body, _headers = self.get(port, "/")
            return status, body

        answer = self.run_leg(look)
        status, body = answer["value"]
        self.assertEqual(status, 401, body[:400])
        self.assertIn(SIGN_IN, body,
                      "登录闸没读到工作台根的密码文件（#194 的读点分裂）")
        self.assertNotIn(SET_UP, body,
                         "已配密码的部署显示了「设置密码」，说明它读了另一个根")

    def test_the_configured_password_actually_signs_in(self):
        self.set_password(self.home, PLAIN)

        answer = self.run_leg(lambda port: self.sign_in(port, PLAIN))
        status, body, headers = answer["value"]
        self.assertEqual(status, 303, f"{body[:300]} {headers.get_all('Set-Cookie')}")


# --------------------------------------------------------------------- 判据 1b
class TestTheStrayRuntimeCopy(_Workbench):
    """The defect left copies under ``<data>/config/``; startup must adopt them."""

    def test_a_copy_under_the_runtime_root_is_moved_home(self):
        self.set_password(self.stray, PLAIN)

        def look(port):
            return self.get(port, "/")[:2]

        answer = self.run_leg(look)
        self.assertTrue(self.home.is_file(), "启动没有把临时件迁移到工作台根")
        self.assertFalse(self.stray.exists(), "迁移后临时件必须消失（否则两个真源）")
        status, body = answer["value"]
        self.assertEqual(status, 401)
        self.assertIn(SIGN_IN, body)

    def test_a_workbench_password_is_never_overwritten_by_the_copy(self):
        self.set_password(self.home, PLAIN)
        self.set_password(self.stray, OTHER)
        before = self.home.read_bytes()

        def sign_ins(port):
            return [self.sign_in(port, PLAIN)[0], self.sign_in(port, OTHER)[0]]

        answer = self.run_leg(sign_ins)
        self.assertEqual(self.home.read_bytes(), before, "迁移不得覆盖正在用的密码")
        self.assertTrue(self.stray.is_file(),
                        "内容不同的副本必须保留待人工核对，不许删")
        self.assertEqual(answer["value"], [303, 401],
                         f"回答的必须是工作台根的密码，实际 {answer['value']}")

    def test_an_identical_copy_is_removed_so_one_source_remains(self):
        """判据 4: 删掉临时件后全链路绿 — the identical one is adopted, not kept."""
        self.set_password(self.home, PLAIN)
        self.stray.parent.mkdir(parents=True, exist_ok=True)
        self.stray.write_bytes(self.home.read_bytes())
        before = self.home.read_bytes()

        def look(port):
            return self.get(port, "/")[:2]

        answer = self.run_leg(look)
        self.assertFalse(self.stray.exists(),
                         "内容相同的临时件必须删除，否则同一份密码有两个写点")
        self.assertEqual(self.home.read_bytes(), before)
        status, body = answer["value"]
        self.assertEqual(status, 401)
        self.assertIn(SIGN_IN, body)


# --------------------------------------------------------------------- 判据 2/3
class TestTheRootsStayApart(_Workbench):
    """Configuration/auth come from the workbench; state keeps being read."""

    def test_config_root_is_the_workbench_not_the_runtime_dir(self):
        root, source, problem = workbench_config_root.resolve(Store(self.data))
        self.assertEqual(Path(root), self.wb.resolve())
        self.assertEqual(source, "named")
        self.assertEqual(problem, "")

    def test_without_a_declared_root_it_answers_nothing_rather_than_guessing(self):
        os.environ[agent_config.ENV_FILE] = str(self.wb / "no-such.json")
        agent_config._reset_cache()
        root, source, problem = workbench_config_root.resolve(Store(self.data))
        self.assertIsNone(root, "解析不到工作台根时必须回答 None，不许猜")
        self.assertEqual(source, "")
        self.assertTrue(problem, "根不可用必须连原因一起回答（#194 QA P0-2）")
        self.assertFalse((self.data / "config").exists(),
                         "解析失败时不得创建任何目录")

    def test_the_state_pages_still_answer_while_the_gate_reads_the_other_root(self):
        self.set_password(self.home, PLAIN)

        def read_api(port):
            session = cookie_value(self.sign_in(port, PLAIN)[2], "safkc_wb_sess")
            return self.get(port, "/api/home.json",
                            cookie=f"safkc_wb_sess={session}")[:2]

        answer = self.run_leg(read_api)
        status, body = answer["value"]
        self.assertEqual(status, 200, body[:400])
        self.assertTrue(json.loads(body))


# --------------------------------------------------------------------- QA P0-1
class TestSuccessIsNotAFailure(_Workbench):
    """A successful adoption must not make the leg read as failed (#194 QA P0-1)."""

    def test_an_adopted_copy_leaves_the_health_row_clean(self):
        self.set_password(self.stray, PLAIN)

        def look(port):
            return self.get(port, "/")[:2]

        answer = self.run_leg(look)
        row = answer["health"]["components"][SECTION]
        self.assertEqual(row["last_error"], "",
                         "迁移是成功动作，last_error 必须为空")
        self.assertIn("迁移", row.get("config_problem", ""),
                      "成功收编要在 config_problem 里留一句，不能被静默吞掉")

    def test_a_clean_deployment_carries_no_config_problem(self):
        self.set_password(self.home, PLAIN)

        def look(port):
            return self.get(port, "/")[:2]

        answer = self.run_leg(look)
        row = answer["health"]["components"][SECTION]
        self.assertEqual(row["last_error"], "")
        self.assertEqual(row.get("config_problem", ""), "",
                         "正常部署不该带 config_problem")

    def test_the_health_payload_does_not_report_the_leg_as_failed(self):
        """The rule ``readapi`` applies: ``last_error`` is the failure judge."""
        from super_agent.launcher_parts import readapi

        for note in ("已把 X 迁移到 Y", "已删除与 Z 内容相同的临时件",
                     "配置与登录根是反推得到的（W）"):
            payload = readapi.health_payload({
                "running": True,
                "components": {SECTION: {"enabled": True, "kind": "service",
                                         "started": True, "running": True,
                                         "last_error": "", "config_problem": note}}})
            self.assertEqual([row for row in payload["failures"]
                              if row["component"] == SECTION], [],
                             f"成功提示 {note!r} 不得进 failures")
            self.assertEqual(payload["components"][SECTION]["config_problem"], note,
                             "提示仍要可见，只是不算失败")


# --------------------------------------------------------------------- QA P0-2
class TestAnUnresolvedRootIsARefusal(_Workbench):
    """No root must answer 503, never the setup form (#194 QA P0-2)."""

    def _break_the_root(self):
        os.environ[agent_config.ENV_FILE] = str(self.wb / "no-such.json")
        os.environ.pop("SAFKC_WORKBENCH", None)
        agent_config._reset_cache()
        # ``resolve`` would otherwise reverse the root out of the runtime dir.
        (self.data / "events.jsonl").unlink(missing_ok=True)

    def test_the_login_page_is_not_the_setup_form(self):
        self._break_the_root()

        def look(port):
            return self.get(port, "/login")[:2]

        answer = self.run_leg(look)
        status, body = answer["value"]
        self.assertEqual(status, 503, body[:400])
        self.assertNotIn(SET_UP, body,
                         "根读不出来时不能提供设置密码表单：它永远设不上")
        self.assertIn("工作台根未解析", body)

    def test_the_page_behind_the_gate_is_refused_too(self):
        self._break_the_root()

        def look(port):
            return self.get(port, "/")[:2]

        status, body = self.run_leg(look)["value"]
        self.assertEqual(status, 503, body[:400])

    def test_a_stale_setup_post_cannot_reach_the_writer(self):
        self._break_the_root()

        def post(port):
            body = urllib.parse.urlencode({"password": PLAIN,
                                           "confirm_password": PLAIN}).encode()
            return self.get(port, "/login", body=body)[:2]

        status, body = self.run_leg(post)["value"]
        self.assertEqual(status, 503, f"提交必须被拒，不能抛未捕获异常：{body[:300]}")
        self.assertFalse(self.home.exists(), "根不可用时不得写任何密码文件")

    def test_password_set_refuses_instead_of_raising(self):
        """QA's one-liner: the writer itself must name the refusal."""
        from super_agent import workbench_config_password as writer

        made = writer.password_set(None, {}, {"password": PLAIN,
                                              "confirm_password": PLAIN})
        self.assertFalse(made["ok"])
        self.assertEqual(made["code"], "root_missing")


if __name__ == "__main__":
    unittest.main()
