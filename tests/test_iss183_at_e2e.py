"""#183 遗留项一：AT 端到端验收的场景 2／3／4。

#110 正文的判据是「至少四条端到端场景通过」。场景 1（AT 澄清 → READY → 批准 →
派 worker/QA → 交付 → 关单，全链走真实单 #158）**不在本文件里**：它跑在 #158 的
真实生命周期上，而 #158 仍是 ``stage:on-hold``。结论与缺口记在 #183 的评论，不用
一个假绿把它盖过去。

三条场景各自的可证伪点是「**真生产者写进去的东西，引擎真能读到并拒绝**」：

* 场景 2 修订变更：AT 与 supervisor 的评论由 ``requirement_cli.cmd_publish`` /
  ``cmd_approve`` 真的经 HTTP 层发出，引擎从同一份评论表读出，旧 Assignment 必须
  变成 ``waiting_requirement``，旧版本的交付不得推进状态。
* 场景 3 过期答案：问卷由引擎自己 ``ensure_question`` 落到 state 根，服务用
  ``launcher_parts.at_service`` 的**生产同款** resolver（绑本 store 根），旧 revision
  的页面必须 410 且答案不保存、不回传。
* 场景 4 双标签冲突：源的 ``flow()`` 抛 ``FlowError``（等价于 issue 同时带
  ``flow:at`` 与 ``flow:standard``），引擎必须停止该 issue 并落 ``flow.conflict[user]``，
  一条 Assignment 都不建。

脚手架（假 GitHub、真 config 根、两条 HTTP 出口）在 ``iss183_support``；那是
``test_at_binding_e2e.py`` 与 ``test_iss128_history_complete.py`` 已经建立的范式：
用真生产者，不手写引擎要读的数据。

Run: ``python -m pytest tests/test_iss183_at_e2e.py -q``
"""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from typing import ClassVar

from super_agent import at_serve
from super_agent import requirements as req
from super_agent.launcher_parts.at_service import build_at_service
from super_agent.store import Store
from tests.iss183_support import (
    THREAD,
    Patched,
    package,
    question_package,
)


class Scenario2RevisionChange(Patched):
    """场景 2：新 revision 暂停旧 Assignment，旧交付不推进新版本。"""

    def test_new_revision_pauses_the_old_assignment(self):
        first = package()
        self.assertEqual(self.publish(first), 0)
        self.assertEqual(self.approve(first), 0)
        engine = self.engine()
        engine.run_once()
        assignment = self.assignment(engine)
        self.assertEqual(assignment["status"], "working")
        self.assertEqual(assignment["revision"], 1)

        second = package(2, questions=["which boundary?"], objective="changed X")
        self.assertEqual(self.publish(second), 0)
        engine.run_once()
        self.assertEqual(self.assignment(engine)["status"], "waiting_requirement")
        current = req.current(engine.store.load_index()["requirements"], THREAD)
        self.assertEqual(current["revision"], 2)
        self.assertEqual(current["status"], "clarifying")

    def test_a_delivery_of_the_old_revision_does_not_advance_anything(self):
        first = package()
        self.publish(first)
        self.approve(first)
        engine = self.engine()
        engine.run_once()
        self.publish(package(2, questions=["which boundary?"], objective="changed X"))
        engine.run_once()
        self.deliver(first, 5000)
        engine.run_once()
        assignment = self.assignment(engine)
        self.assertEqual(assignment["status"], "waiting_requirement")
        self.assertIsNone(assignment.get("delivery_comment_id"))

    def test_a_new_ready_revision_forks_a_new_assignment(self):
        first = package()
        self.publish(first)
        self.approve(first)
        engine = self.engine()
        engine.run_once()
        self.publish(package(2, questions=["which boundary?"]))
        engine.run_once()
        ready = package(3, objective="changed X")
        self.publish(ready)
        self.approve(ready)
        engine.run_once()
        self.assertEqual(self.assignment(engine, seq=1)["status"],
                         "waiting_requirement")
        forked = self.assignment(engine, seq=2)
        self.assertEqual(forked["status"], "working")
        self.assertEqual(forked["revision"], 3)


class Scenario3StaleAnswer(Patched):
    """场景 3：旧 revision 的问卷页面 410，答案不保存、不回传。"""

    def _serve(self, received: list):
        service, reason = build_at_service(self.cfg(), Store(self.state),
                                           transport=lambda sid, text:
                                           received.append((sid, text)))
        self.assertEqual(reason, "", "the AT service was switched off")
        server = at_serve.serve(
            root=self.state, port=self.port,
            transport=lambda sid, text: received.append((sid, text)),
            requirement_resolver=service.requirement_resolver,
            binding_resolver=service.binding_resolver)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def _filed_question(self):
        self.publish(question_package())
        engine = self.engine()
        engine.run_once()
        files = self.questions()
        self.assertEqual(len(files), 1, "the engine filed no question")
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_the_old_revision_page_is_gone_and_nothing_is_sent(self):
        record = self._filed_question()
        self.assertEqual(record["revision"], 1)
        self.assertEqual(record["sid"], "session_at")

        received: list = []
        self._serve(received)
        link = at_serve.url(self.port, record["id"])

        # Publishing revision 2 moves the current requirement; the r1 link is
        # then stale for both verbs - a GET must not render a live form, and a
        # POST must not save or send.
        self.publish(package(2, questions=["which boundary?"], objective="changed X"))
        self.engine().run_once()
        for opener in (lambda: urllib.request.urlopen(link, timeout=5),
                       lambda: urllib.request.urlopen(
                           link, data=urllib.parse.urlencode(
                               {"choice": "core"}).encode(), timeout=5)):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                opener().read()
            self.assertEqual(caught.exception.status, 410)
            self.assertIn("已过期", caught.exception.read().decode("utf-8"))
        self.assertEqual(received, [], "a stale answer was sent to the AT session")
        saved = json.loads((self.state / "atserve" / "questions" /
                            f"{record['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["answer"], "")
        self.assertNotIn("answer_file", saved)

    def test_the_current_revision_answer_does_reach_the_bound_at(self):
        record = self._filed_question()
        received: list = []
        self._serve(received)
        body = urllib.request.urlopen(
            at_serve.url(self.port, record["id"]),
            data=urllib.parse.urlencode({"choice": "core"}).encode(),
            timeout=5).read().decode("utf-8")
        self.assertIn("已确认", body)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], "session_at")
        saved = json.loads((self.state / "atserve" / "questions" /
                            f"{record['id']}.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["submitted"])


class Scenario4DualLabels(Patched):
    """场景 4：两个 flow 标签同时存在 ⇒ 停止执行，交 supervisor。

    The two tags are **real labels** on the fake issue, so the conflict goes
    through ``LiveSource.flow`` -> ``flow.from_labels`` - the same call
    production makes. Injecting an exception instead would leave the tag->flow
    step untested: mutating ``from_labels`` to swallow ``FlowError`` then keeps
    this file green (QA cid ``7331781578`` §2.2/§2.3).

    Order matters: ``requirement_cli._refuse_standard`` itself calls
    ``from_labels``, so the tags are flipped **after** publish and approve.
    Flipping first would make the publish fail instead of the engine stopping.
    """

    DUAL: ClassVar[list[str]] = ["flow:at", "flow:standard"]

    def test_a_conflicting_tag_pair_stops_the_issue(self):
        first = package()
        self.publish(first)
        self.approve(first)
        self.github.labels = list(self.DUAL)
        engine = self.engine()
        summary = engine.run_once()
        index = engine.store.load_index()
        self.assertEqual(summary.get("assignments", 0), 0)
        self.assertEqual(index.get("assignments") or {}, {})
        record = index["issues"][THREAD]
        self.assertEqual(record["flow"], "invalid")
        self.assertIn("flow.conflict[user]",
                      [row["reason"] for row in record["needs_person"]])

    def test_the_conflict_also_blocks_existing_work(self):
        first = package()
        self.publish(first)
        self.approve(first)
        engine = self.engine()
        engine.run_once()
        self.assertEqual(self.assignment(engine)["status"], "working")
        self.github.labels = list(self.DUAL)
        engine.run_once()
        assignment = self.assignment(engine)
        self.assertEqual(assignment["status"], "blocked")
        self.assertEqual(assignment["flow_hold_reason"], "flow.conflict[user]")

    def test_one_label_alone_still_runs(self):
        first = package()
        self.publish(first)
        self.approve(first)
        engine = self.engine()
        engine.run_once()
        self.assertNotEqual(self.assignment(engine)["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
