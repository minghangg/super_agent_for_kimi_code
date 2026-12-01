"""#165 round 5: the frame is signed by the key that was **verified**.

QA cid 7297123307 reproduced this: the gate read ``comment["session_key"]``
(round 4 边界 1), but the line handed to the PM was signed with the title's
``who``. The frame therefore arrived from a real supervisor and claimed to be
from a session that does not exist - or from a different supervisor entirely.
Same function, two sources for one identity: "校验读 token、署名读标题".

The fix is structural rather than cosmetic: ``verified_sender`` returns the key
that passed the gate and ``wake`` can only sign with that value, so there is no
longer a second reading of the title to fall behind. These tests keep it that
way by forcing the two apart and asserting on what the bus received.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from iss165_support import KEY, PM, REPO, SUPERVISOR, WORKER, LiveEngine

from super_agent import envelope
from super_agent.engine_parts import supervisor_signal

OTHER_SUPERVISOR = "supervisor-0000beef"


class TheSignatureIsTheVerifiedKey(unittest.TestCase):
    """The title may say anything; the signature comes from the token."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165s_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = LiveEngine(self.root)
        # A second supervisor session that exists on this machine: the QA repro
        # signed a frame with it while the token named the first one.
        sessions = json.loads((self.root / "sessions.json").read_text(
            encoding="utf-8"))
        sessions[OTHER_SUPERVISOR] = {"id": "session_sup_other"}
        (self.root / "sessions.json").write_text(json.dumps(sessions),
                                                 encoding="utf-8")

    def _wake(self, who_in_title: str, token: str, cid: int) -> str:
        body = (f"[{who_in_title}]-[退回]-[{PM}]-[lwa]-[{cid}] x\n"
                f"<!-- session: {token} -->")
        env = envelope.legacy_map(body, repo=REPO, issue=155, cid=cid)
        # The production source stamps ``session_key`` from the body token; the
        # test does the same read so the two cannot drift here either.
        from super_agent import markers
        return supervisor_signal.wake(
            self.live.engine, {}, KEY, 155,
            {"id": cid, "body": body,
             "session_key": markers.read_session_token(body)}, env)

    def test_a_title_naming_no_such_session_is_not_the_signature(self):
        # QA repro 1: ``supervisor-doesnotexist`` in the title, real token.
        self._wake("supervisor-doesnotexist", SUPERVISOR, 1600)
        self.assertEqual(len(self.live.sent), 1, "真 supervisor 的退回仍须投帧")
        text = self.live.sent[0][1]["text"]
        self.assertNotIn("supervisor-doesnotexist", text)
        self.assertIn(SUPERVISOR, text)

    def test_a_title_naming_another_supervisor_is_not_the_signature(self):
        # QA repro 2: the title points at a *different live* supervisor.
        self._wake(OTHER_SUPERVISOR, SUPERVISOR, 1601)
        self.assertEqual(len(self.live.sent), 1)
        text = self.live.sent[0][1]["text"]
        self.assertNotIn(OTHER_SUPERVISOR, text)
        self.assertIn(f"（{SUPERVISOR}）", text)

    def test_a_bare_supervisor_key_signs_its_own_frame(self):
        # The default deployment (``supervisor_keys: ["supervisor"]``) must sign
        # with the key it was actually verified under, not with the title.
        live = LiveEngine(self.root, supervisor_sid="session_sup_bare",
                          supervisor_key="supervisor")
        self.live = live
        self._wake("supervisor-6186a44d", "supervisor", 1602)
        self.assertEqual(len(live.sent), 1)
        self.assertIn("（supervisor）", live.sent[0][1]["text"])

    def test_an_unverified_author_gets_no_frame_and_no_signature(self):
        # The gate is unchanged: a worker token still sends nothing.
        self._wake(SUPERVISOR, WORKER, 1603)
        self.assertEqual(self.live.sent, [])


class VerifiedSenderAnswersBothQuestions(unittest.TestCase):
    """One function, one answer: may it wake, and under which name."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="iss165vs_")
        self.addCleanup(tmp.cleanup)
        self.live = LiveEngine(Path(tmp.name))

    def test_the_verified_key_is_returned(self):
        self.assertEqual(
            supervisor_signal.verified_sender(
                self.live.engine, {"session_key": SUPERVISOR}), SUPERVISOR)

    def test_an_unknown_or_missing_key_returns_nothing(self):
        for comment in ({"session_key": WORKER}, {"session_key": ""},
                        {"body": f"[{SUPERVISOR}]-[退回]-[{PM}]-[lwa] x"}):
            with self.subTest(comment=comment):
                self.assertEqual(
                    supervisor_signal.verified_sender(self.live.engine, comment),
                    "")

    def test_sender_verified_is_its_boolean(self):
        for comment in ({"session_key": SUPERVISOR}, {"session_key": WORKER},
                        {"body": "x"}):
            with self.subTest(comment=comment):
                self.assertEqual(
                    supervisor_signal.sender_verified(self.live.engine, comment),
                    bool(supervisor_signal.verified_sender(
                        self.live.engine, comment)))


if __name__ == "__main__":
    unittest.main()
